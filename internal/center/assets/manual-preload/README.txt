Ventoy Linux setup — package installed, not applied

Run the full setup and automatic checks: sudo ventoy-linux-setup
To install/update only the center's matching software, add --software.
See /root/README-ventoy-software.txt for package selection and checks.

The installer preinstalled the native ventoy-linux-setup package offline. On
Ubuntu/Debian, kernel locking and APT automatic-update protection are applied
before first boot. The rest of setup is not run by this hook. After booting the
installed system, run:

  sudo ventoy-linux-setup

Optionally set a hostname: sudo ventoy-linux-setup --hostname server01

Replace server01 with your desired hostname, or omit --hostname to keep the
installation hostname. Default accounts after setup: user / ventoy and
root / ventoy. Use --keep-passwords to preserve existing account passwords.

The package configures and checks SSH, hostname, DHCP on unconfigured wired
interfaces, kernel locking, disabled automatic updates, CLI and E610 drivers,
then installs and verifies the center's matching default software group.
The command prints VERIFIED or PENDING, and does not automatically reboot.

Before running setup, login still uses the accounts/passwords chosen during
installation. Preinstalling the package does not enable SSH or change passwords.

Verify package integrity:
  dpkg --verify ventoy-linux-setup   # Ubuntu / Debian
  rpm -V ventoy-linux-setup          # CentOS / Rocky / AlmaLinux / RHEL

--apply remains a compatible alias for full setup. Subsequent check:
  sudo ventoy-linux-setup --check
