#!/bin/bash
# vmlab: makes a fresh Ubuntu cloud image into an FFTCalculator test machine. cloud-init runs it once, as root, after it
# has created the users and installed the packages (user-data's runcmd). Its settings come from /opt/vmlab/config.sh.
# Progress goes to /var/log/vmlab-provision.log and to the serial port, which the host writes to a file: vmlab reads
# 'VMLAB DONE ok' there and takes the VM's 'base' snapshot once cloud-init has powered the VM off.
set -u
. /opt/vmlab/config.sh

say() {
	local line="VMLAB $(date +%Y-%m-%dT%H:%M:%S) $*"
	echo "$line" >> /var/log/vmlab-provision.log
	echo "$line" > /dev/ttyS0 2>/dev/null || true
}
fail=()

say "provisioning on $(. /etc/os-release; echo "$PRETTY_NAME") kernel $(uname -r)"

# Extra disks: told apart by size (each one's size differs), whole disk, one partition, mounted by UUID.
root_disk=$(lsblk -no PKNAME "$(findmnt -no SOURCE /)" | head -1)
taken=" "
for i in "${!DISK_SIZES[@]}"; do
	want=$(( ${DISK_SIZES[$i]} * 1024 * 1024 * 1024 ))
	best=""; best_diff=""
	while read -r name size type; do
		[ "$type" = disk ] || continue
		[ "$name" = "$root_disk" ] && continue
		case "$taken" in *" $name "*) continue;; esac
		[ "$(lsblk -no TYPE "/dev/$name" | grep -c part)" = 0 ] || continue
		diff=$(( size > want ? size - want : want - size ))
		if [ -z "$best" ] || [ "$diff" -lt "$best_diff" ]; then best=$name; best_diff=$diff; fi
	done < <(lsblk -bdno NAME,SIZE,TYPE)
	mount_point=${DISK_MOUNTS[$i]}; fs=${DISK_FS[$i]}; label=${DISK_LABELS[$i]}
	if [ -z "$best" ] || [ "$best_diff" -gt $(( 512 * 1024 * 1024 )) ]; then
		fail+=("no blank ${DISK_SIZES[$i]} GB disk for $mount_point"); say "FAIL no blank disk for $mount_point"; continue
	fi
	taken="$taken$best "
	dev=/dev/$best
	case "$fs" in ext4) ptype=L ;; vfat) ptype=c ;; *) ptype=7 ;; esac    # Linux; FAT32 (LBA); exFAT
	echo "type=$ptype" | sfdisk --quiet --label dos "$dev"
	udevadm settle
	part=$(lsblk -lnpo NAME,TYPE "$dev" | awk '$2 == "part" {print $1; exit}')
	case "$fs" in
		ext4) mkfs.ext4 -q -L "$label" "$part" ;;
		vfat) mkfs.vfat -n "$label" "$part" >/dev/null ;;
		exfat) mkfs.exfat -L "$label" "$part" >/dev/null ;;
	esac
	uuid=$(blkid -s UUID -o value "$part")
	mkdir -p "$mount_point"
	esc=$(printf '%s' "$mount_point" | sed 's/ /\\040/g')
	if [ "$fs" = ext4 ]; then opts=defaults,nofail; else opts="defaults,nofail,uid=$TEST_USER,gid=$TEST_USER,umask=022"; fi
	echo "UUID=$uuid $esc $fs $opts 0 2" >> /etc/fstab
	mount "$mount_point" || fail+=("cannot mount $mount_point")
	[ "$fs" = ext4 ] && chown "$TEST_USER:$TEST_USER" "$mount_point"
	say "disk $best ($(( $(lsblk -bdno SIZE "$dev") / 1024 / 1024 / 1024 )) GB) -> '$mount_point' $fs"
done

# Desktop: the test user logged in automatically. X11 where GNOME still has it (24.04); Ubuntu 26.04's GNOME is Wayland
# only, and X11 apps reach it through Xwayland on :0 (vmlab run --desktop takes the session's own variables).
if [ "$DESKTOP" = 1 ]; then
	mkdir -p /etc/gdm3
	cat > /etc/gdm3/custom.conf <<EOF
[daemon]
AutomaticLoginEnable=true
AutomaticLogin=$TEST_USER
WaylandEnable=false
EOF
	systemctl set-default graphical.target >/dev/null 2>&1
	# No screen lock, no blanking: a test window must stay visible.
	mkdir -p /etc/dconf/db/local.d /etc/dconf/profile
	printf 'user-db:user\nsystem-db:local\n' > /etc/dconf/profile/user
	printf '[org/gnome/desktop/session]\nidle-delay=uint32 0\n[org/gnome/desktop/screensaver]\nlock-enabled=false\n' \
		> /etc/dconf/db/local.d/00-vmlab
	dconf update 2>/dev/null || true
	say "desktop: $TEST_USER logs in automatically"
fi

# The image stays as built: no unattended upgrades, and cloud-init never runs again (the seed CD is taken out).
systemctl disable --now unattended-upgrades >/dev/null 2>&1 || true
touch /etc/cloud/cloud-init.disabled

# Report.
say "REPORT os=$(. /etc/os-release; echo "$PRETTY_NAME")"
say "REPORT locale=$(locale 2>/dev/null | awk -F= '/^LANG=/{print $2}') system_lang=$(awk -F= '/^LANG=/{print $2}' /etc/default/locale 2>/dev/null)"
home=$(getent passwd "$TEST_USER" | cut -d: -f6)
if [ -d "$home" ]; then say "REPORT home=$home"; else fail+=("no home for $TEST_USER"); fi
for i in "${!DISK_MOUNTS[@]}"; do
	m=${DISK_MOUNTS[$i]}
	if findmnt -no FSTYPE "$m" >/dev/null 2>&1; then
		say "REPORT mount '$m' fs=$(findmnt -no FSTYPE "$m") size=$(df -h --output=size "$m" | tail -1 | tr -d ' ')"
	else
		fail+=("$m not mounted")
	fi
done
if [ "$DESKTOP" = 1 ] && ! dpkg -s gdm3 >/dev/null 2>&1; then fail+=("desktop requested but gdm3 is not installed"); fi
if [ ${#fail[@]} -eq 0 ]; then say "DONE ok"; else say "DONE fail: $(IFS=';'; echo "${fail[*]}")"; fi
