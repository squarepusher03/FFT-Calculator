"""The data folders every entry point uses, read once from the settings file.

Both folders come from app_config (data_root and cdf_dir) and are named the way
this platform names them: 'E:/...' on Windows, '/mnt/e/...' on WSL/Linux, so
main, ffttest, download, burst_times and the rest run on either platform
without editing paths.

DATA_DIR is the folder CDFs are downloaded to and read from.
"""

import os

import app_config

# The app's working-files folder; the cache, logs and run outputs live under it.
DATA_ROOT = app_config.data_root()

DATA_DIR          = app_config.cdf_dir()          # the settings file's cdf_dir
PICKLE_ROOT       = f'{DATA_ROOT}/.serialized'
CORRUPTED_LOG     = f'{DATA_ROOT}/corrupted.txt'
INTERVAL_MANIFEST = f'{DATA_ROOT}/.manifest'
BINNING_DIR       = f'{DATA_ROOT}/.binning'
# Per-run output: each run gets its own subfolder, named by its wall-clock start
# time, holding that run's CSVs (one per field), interval manifests and bin
# READMEs. See plot_biggest_spikes.make_batch_run_dir.
BATCH_DIR         = f'{DATA_ROOT}/batches'
