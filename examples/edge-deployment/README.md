# Native edge deployment

This example installs a small POSIX shell demonstration process and a systemd unit. Replace
`payload/bin/app.sh` with your release payload and adjust the installer and readiness check.
The example does not require Docker or target-side Python.

The target must be Ubuntu on aarch64, have a root-capable ADB USB shell or preconfigured root
SSH key authentication, and provide `/bin/sh`, coreutils (including `mv -T`), tar, systemd and jq.
The jq requirement belongs to the sample probe; your own script can produce JSON another way.
Create `/etc/robot/device-id` during device initialization with a distinct ID such as `robot-001`.
Do not copy the same ID to several devices. Configure trusted SSH host keys before deployment.

From this directory:

```bash
sh scripts/package.sh
rigyard validate
rigyard deploy run robot-app --target usb --dry-run --non-interactive
rigyard device discover --deployment robot-app --target usb --non-interactive
rigyard deploy run robot-app --target usb
rigyard deploy run robot-app --target lan --device robot-001 --non-interactive
```

For the LAN target, enable Avahi on the target and install `robot-ssh.service` in
`/etc/avahi/services/`; keep its port consistent with sshd. Rigyard's workstation needs
`avahi-browse` and a running Avahi daemon for mDNS discovery. Discovery resolves an IP and
uses the advertised host name as SSH HostKeyAlias; provision a trusted
`hostname.local` known_hosts entry (HostKeyAlias is looked up literally, including at nonstandard ports). Both SCP and SSH use the same trust and port settings.

For an explicit address or SSH configuration alias:

```bash
rigyard deploy run robot-app --target ssh-fixed --non-interactive \
  --set deployments.robot-app.targets.ssh-fixed.host=192.168.10.50
```

Script selection produces metadata for display and records. The script is executed again
before any deployment step; a failure or changed device ID stops deployment. Discovery with
one eligible device still requires an explicit interactive choice or `--device`.

The installer verifies the uploaded checksum before unpacking a trusted project archive into
`/opt/robot-app/releases/demo-1`. Reusing a version requires the same artifact hash; choose a new
RELEASE and update payload/VERSION for a different release. Installation failures retain the
stage directory and logs. There is no automatic rollback. The readiness command checks systemd
process state; use an application-specific health probe for production services.

USB hardware and physical reboot need separate on-device acceptance. Local protocol tests are
not evidence that an RK3588 USB link or physical power/reboot path has been validated.
