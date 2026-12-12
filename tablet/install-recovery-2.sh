#!/system/bin/sh
# SuperSU 2.46 runs /system/su.d/* from daemonsu at boot.
# install-recovery.sh also calls install-recovery-2.sh, but this
# tablet's boot path did not reach that file. The su.d copy does.
trap '' HUP
/system/bin/sh /system/etc/glitch-charge.sh >/dev/null 2>&1 &
