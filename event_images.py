"""
Event images: every requested probe stacked on one time axis, one PNG per
group of selected events, per field. Written next to the MMS<n> folders:

  <request folder>/event_images/<B|E>/MMS<probe>_<start>.png

Which images:
  * Events of one field whose start times lie within SAME_START_S (5 s) of an
    image's first event share that image. It is named after that first event
    and runs to the latest end among its events.
  * If one event in such a group lasts at least LONG_RATIO (2x) as long as the
    next longest, it ALSO gets an image of its own over its whole duration,
    showing everything the probes recorded inside it; events running past its
    end are cut off there. The group's image is still written without it: it
    ends where the next longest ends and is named after its earliest remaining
    event, so the two names cannot collide.
  * Rows: every requested probe, MMS1 at the top, each drawing that probe's
    FFTs across the whole image window. A probe with nothing there gets a
    'No data' row. The f_ce line is drawn when the request has it on.

Drawn from the same pieces graph.png uses (the grids event_export.prepare_export
bins, ShortIntervalPlotter._draw_onto, event_export's title) on a bare Figure,
so it is safe off the main thread. The FFTs for every image window must already
be computed: pass fft_windows(...) to event_export.prepare_export.
"""
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Tuple

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter

import event_export as ee

IMAGES_DIR   = 'event_images'
SAME_START_S = 5.0
LONG_RATIO   = 2.0
ROW_HEIGHT_IN = 3.2


@dataclass(frozen=True)
class ImagePlan:
	field: str
	anchor: ee.Event            # the event the image is based on, and named after
	start: datetime
	end: datetime
	kind: str                   # 'group' or 'long'
	members: Tuple[ee.Event, ...]

	@property
	def name(self):
		return f'MMS{self.anchor.probe}_{ee.name_ts(self.anchor.start)}.png'


def _plans_for_group(fld, group, field_events, long_ratio):
	"""The ImagePlans for one start group of field `fld`: one group image, plus a
	'long' image when the longest event is at least long_ratio times the next."""
	by_length = sorted(group, key=lambda event: (-event.duration_s, event.start, event.probe))
	if len(group) >= 2 and by_length[0].duration_s >= long_ratio * by_length[1].duration_s:
		longest = by_length[0]
		others = [event for event in group if event is not longest]
		overlapping = tuple(event for event in field_events
		                    if event.start < longest.end and event.end > longest.start)
		return [ImagePlan(fld, longest, longest.start, longest.end, 'long', overlapping),
		        ImagePlan(fld, others[0], others[0].start, max(event.end for event in others), 'group',
		                  tuple(others))]
	return [ImagePlan(fld, group[0], group[0].start, max(event.end for event in group), 'group', tuple(group))]


def plan_images(events, same_start_s=SAME_START_S, long_ratio=LONG_RATIO):
	"""Every ImagePlan for the selected events, ordered by field then start."""
	plans = []
	for field in ee.FIELDS:
		# By start only, and stable: events sharing a start keep the order they
		# came in, so the event that started a grouped row (listed first by
		# EventGroup.as_events) names the image, just as it would ungrouped.
		field_events = sorted((event for event in events if event.field == field), key=lambda event: event.start)
		group = []
		for event in field_events:
			if group and (event.start - group[0].start).total_seconds() <= same_start_s:
				group.append(event)
				continue
			if group:
				plans.extend(_plans_for_group(field, group, field_events, long_ratio))
			group = [event]
		if group:
			plans.extend(_plans_for_group(field, group, field_events, long_ratio))
	plans.sort(key=lambda plan: (ee.FIELDS.index(plan.field), plan.start, plan.anchor.probe))
	return plans


def fft_windows(plans, probes):
	"""{(field, probe): [(start, end, False), ...]}: every probe over every
	image window -- the extra FFTs the images need, in prewarm's window form."""
	windows = {}
	for plan in plans:
		for probe in probes:
			windows.setdefault((plan.field, probe), []).append((plan.start, plan.end, False))
	return windows


def draw_image(path, plan, probes, settings, plotter, log=print, binned=None):
	"""Draw one plan to `path`. Returns the path, or None (nothing written) when
	no probe has any FFT rows in the window. binned: the request's
	event_export.BinnedFfts (default: the last prepare_export's), which must hold
	every probe over the plan's window (fft_windows)."""
	store = ee.prepared_ffts(binned)
	n_rows = len(probes)
	fig = Figure(figsize=(ee.CHUNK_FIG_W, ROW_HEIGHT_IN * n_rows + 1.2), layout='constrained')
	FigureCanvasAgg(fig)
	axes = fig.subplots(nrows=n_rows, ncols=1, squeeze=False)
	span_s = (plan.end - plan.start).total_seconds()
	last_mesh = None                   # the last panel drawn; the shared colorbar is built from it
	for row, probe in enumerate(probes):
		ax = axes[row][0]
		grid = store.get(plan.field, probe, plan.start, plan.end)
		if grid is None:
			ax.text(0.5, 0.5, f'No data\nMMS{probe}', ha='center', va='center', transform=ax.transAxes)
			ax.set_xticks([])
			ax.set_yticks([])
			ax.set_ylabel(f'MMS{probe}')
			continue
		mean_g, time_bins, channel_edges, bins, n_chan, vmin, vmax, display_dt = grid
		fce = None
		if settings.fce:
			fce = ee.collect_fce(ee.DATA_DIR, ee.PICKLE_ROOT, plan.start, plan.end, probe=probe, download=False)
		last_mesh = plotter._draw_onto(
			ax=ax, mean_g=mean_g, time_bins=time_bins, ye=channel_edges, bins=bins, n_chan=n_chan,
			vmi=vmin, vma=vmax, key=plan.field, pad=ee.PAD, start=plan.start, display_dt=display_dt,
			is_top_row=False, is_bottom_row=(row == n_rows - 1), is_left_col=True, probe=probe, fce=fce,
		)
		if span_s > 0:
			ax.set_xlim(0, span_s)
	if last_mesh is None:
		return None
	axes[-1][0].set_xlabel(f'Seconds since {ee.label_ts(plan.start)} UTC')
	# The end label drops its date when the image ends on the day it starts.
	end_label = ee.label_ts(plan.end) if plan.end.date() != plan.start.date() else ee.label_ts(plan.end)[11:]
	basis = ('its whole duration' if plan.kind == 'long'
	         else f'events starting within {SAME_START_S:g} s of it')
	fig.suptitle(f'{ee._figure_title(plan.field)}\n{ee.label_ts(plan.start)} – {end_label} UTC   '
	             f'(based on MMS{plan.anchor.probe}: {basis})')
	colorbar = fig.colorbar(last_mesh, ax=axes, location='right', shrink=0.9)
	colorbar.formatter = FuncFormatter(lambda x, pos: f'{int(np.log10(x))}')     # ticks show log10(power)
	fig.savefig(path, dpi=150, bbox_inches='tight', format='png')     # format: path may be a .partial
	return path


def write_event_images(settings, plans, probes, cancelled=lambda: False, log=print, binned=None):
	"""Draw every plan into <request folder>/event_images/<field>/. Stops between
	images once `cancelled()` is true. Returns [(plan, path or None), ...] for
	the plans it finished. binned: as draw_image.

	Each image is drawn as a .partial and moved into place once whole; one
	being drawn when the cancel comes is deleted (an older copy, if any, stays)
	and left out of the result."""
	plotter = ee.ShortIntervalPlotter(data_dir=ee.DATA_DIR, pickle_root=ee.PICKLE_ROOT)
	probes = sorted(probes)
	finished = []
	for plan in plans:
		if cancelled():
			break
		field_dir = os.path.join(settings.top_dir, IMAGES_DIR, plan.field)
		os.makedirs(field_dir, exist_ok=True)
		final_path = os.path.join(field_dir, plan.name)
		partial_path = ee._partial(final_path)
		try:
			path = draw_image(partial_path, plan, probes, settings, plotter, log=log, binned=binned)
			# None: nothing was drawn, so there is nothing to keep. A cancel while
			# drawing discards the image and stops.
			if path is None or cancelled():
				ee._drop_partials([partial_path])
				if path is not None:
					log(f'  event image {plan.field} {plan.name}: cancelled while it was being drawn; deleted')
					break
			else:
				ee._commit_partials([(partial_path, final_path)])
				path = final_path
		except BaseException:
			ee._drop_partials([partial_path])
			raise
		log(f'  event image {plan.field} {plan.name} ({plan.kind}): '
		    + ('no FFT rows on any probe -- not written' if path is None else path))
		finished.append((plan, path))
	return finished
