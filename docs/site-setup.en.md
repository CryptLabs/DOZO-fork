# Configure a DOZO installation

[Chinese edition](site-setup.zh-CN.md) · [Deployment](deployment.md)

Run the setup command from the source checkout with Python 3. A simulation-only installation needs a research gateway. Add a station only when you want to collect physical observations.

Use `--research-port` to choose the gateway port (default 8765) and `--studio-port` for the loopback Studio service (default 8769). Each accepts 1 through 65535; choose distinct available ports. Example: `--research-port 18731 --studio-port 18732`.

## Maintain a site with YAML

Copy the [commented example](../configs/project/site.example.yaml) to `configs/project/site.local.yaml`. From a Python environment used for setup, run the following commands.

```sh
uv pip install -r scripts/setup-requirements.txt
python scripts/setup_site.py --from-file configs/project/site.local.yaml
```

For an existing private profile, append `--update`. Fields omitted from an update keep their saved values. On initial setup they inherit the distributed defaults. Lists are replaced as a unit, and so is `arms.ports`: name every serial channel that you keep, or write `ports: {}` to remove them all. Explicit CLI flags apply last. Validation completes before the owner-only runtime file is replaced. The gateway and the station both read that published JSON profile. Apply edited YAML again to publish changes. The browser's listener settings remain a separate, higher-priority runtime override. Keep credentials outside the YAML. Experiment snapshots and benchmark schemas use JSON so that readers can reproduce their exact inputs.

## Create your site profile

```bash
python3 scripts/setup_site.py
python3 web/site_config.py
```

The first command creates `configs/project/site.local.json` with owner-only permissions. The second validates the effective settings and prints the revision of the browser-visible settings. The initial gateway listens on loopback at port 8765. The station and hardware collectors are disabled. The tracked `configs/project/site.json` supplies reusable defaults. Python services and the native camera collector prefer the local file when present.

To expose the gateway on your LAN, use its actual IPv4 address and the HTTPS origin users will open. In this example, replace the documentation IP and hostname with your own values.

```bash
python3 scripts/setup_site.py --update \
  --research-host 192.0.2.40 --browser-origin https://robotics.example:8765 \
  --label 'research=Simulation server'
```

`--research-host` also sets the bind address. To bind all interfaces, add `--listen-host '*'`. Advertised peer addresses must be IPv4. Browser origins support HTTPS hostnames and explicit ports. Use the [HTTPS guide](gateway-https.en.md) to configure trust on client devices.

## Enroll a physical station

First identify the station address, the camera serial printed on the device or reported by its SDK, and each stable serial path under `/dev/serial/by-id/`. Supply just the devices you intend to collect. These environment variables hold the values you identified.

```bash
python3 scripts/setup_site.py --update \
  --workcell-host "$STATION_IPV4" --camera-serial "$CAMERA_SERIAL" \
  --arm-port "arm_A=$ARM_SERIAL_PATH" \
  --label 'workcell=Optics bench' --label 'camera=Overhead camera' \
  --label 'arm_A=Bench manipulator'
```

On a newly commissioned gateway these bindings select the collectors at first use. Subsequent releases retain saved hardware participation. **Hardware → Status** and the Spatial controls manage participation after setup. The command itself only writes the profile. It sends no device commands. The two built-in arm channels identify serial driver slots. You can assign your own model IDs, device names and external observation channels in the Hardware library. Optional example hardware and mesh bindings are in [hardware-inventory.example.json](../configs/project/hardware-inventory.example.json). Copy and edit the example before importing it on a gateway with an empty inventory.

On the research host, from the installed release directory, a local administrator can import the edited inventory file. If the file registers `arm_A` or `arm_B`, first exclude these arms under **Hardware → Status**. The import stops while one of them is included. Subsequent registration and binding changes are available under **Hardware → Devices**.

```bash
runtime/.venv/bin/python deploy/hardware_site_inventory.py --root "$PWD" --profile "$INVENTORY_JSON"
```

| Setting | How to use it |
| --- | --- |
| `--label ROLE=NAME` | Set a display name for `research`, `workcell`, `camera`, `arm_A` or `arm_B`. |
| `--operator-client IPV4` | Explicitly trust an operator device for workflows that require one. The address must be a direct client on a private LAN or tailnet. Repeat for each client. |
| `--browser-origin HTTPS_URL` | Repeat for each permitted user-facing origin. Supplying origins or operator clients replaces that entire list. |
| `--from-file PROFILE` | Initialize the local file from a private schema-v1 profile. Existing commissioned hardware bindings are preserved. |
| `--update` | Modify only the settings supplied in this invocation. Validation runs before the old file is replaced. |
| `--output PATH` | Write a private profile elsewhere. Pass this path to the release tool with `--site-profile`. |

For a custom site, pass the same path to `--output` and `--site-profile`. Use a private directory outside the checkout or a name such as `configs/project/lab.local.json`. Both commands require private profiles under `configs/` to end in `.local.json` and reject profiles under `dozo/`. This keeps site settings out of releases and remote compute bundles. Move any existing custom profile that violates these rules before packaging or deploying. The commands leave existing files in place.

For a private agent model selection, place your site override in `configs/robot_learning/policies/agentic_robotics/agentic_policy_base/policy.local.json` alongside the shipped `policy.json`. Keep provider credentials in the provider’s local credential store or environment. Keep SSH keys, account passwords, hardware identifiers, calibration captures and site inventories in your private deployment storage. The public release excludes `site.local.json`. Use the matching profile on the gateway and station. When upgrading an existing installation, its saved profile takes precedence over the one sent with the release. To change that profile, update the private file on each affected node, validate it and restart the affected services. Choose the actual release location with `--root` and service account with `--user`.

For example, select a provider and list the model IDs your account can use. Replace both example IDs with real ones. Supply the API credential through the provider environment on the machine that runs inference.

```json
{
  "provider": "openai",
  "model": "your-default-model-id",
  "models": ["your-default-model-id", "your-second-model-id"]
}
```

Persistent model weights, datasets and optional training environments can live outside the active release. The sample OpenVLA recipes look in `/opt/dozo/models` and `/opt/dozo/datasets`, and the foundation runtime uses `/opt/dozo/foundation`. Configure the actual paths and install the selected model dependencies before launching a training recipe. [Foundation model setup](foundation-training.en.md)

The installer reserves the administrator ID with a randomly generated verifier. First sign-in requires choosing a password on the host console. From the installed release root run the following command. The prompts read it twice without echoing it.

```bash
runtime/.venv/bin/python deploy/accounts.py --root "$PWD" set-password admin
```

For the optional SSH calibration collector, set `DOZO_SSH_USER` and `DOZO_WORKCELL_ROOT` to your station service account and installed release directory. The calibration procedure requires measured correspondences and a specific bound device. Spatial display positions are schematic until you supply measured placement.

## Ports, rates and limits

Most of these settings of `configs/project/site.json` have no option of their own. Put a changed value under the same names in your YAML file and apply the file with `--update`. For example, `telemetry: {interval_s: 5}` records a host sample every five seconds. The setup command refuses a value outside the range. A change takes effect when the services start again. Recorded samples and runs stay as they are.

| Setting | Default | Range | Meaning |
| --- | --- | --- | --- |
| `network.research.listen_host` | 127.0.0.1 | IPv4 address or `*` | Address on which the gateway accepts connections. `*` accepts them on every interface |
| `network.workcell.listen_host` | 127.0.0.1 | IPv4 address or `*` | The same for the station |
| `network.research.tunnel_port` | 18765 | 1 to 65535 | Local port set aside for an SSH tunnel to the gateway. It must differ from the one of the station |
| `network.workcell.tunnel_port` | 18768 | 1 to 65535 | Local port set aside for an SSH tunnel to the station |
| `network.camera_preview_port` | 8766 | 1 to 65535 | Port of the camera preview on the station |
| `network.studio_port` | 8769 | 1 to 65535 | Port of the Studio service on the research host |
| `camera.sensor_fps` | 30 | 1 to 120 | Frames per second that the sensor records |
| `camera.publish_fps` | 15 | 1 to `camera.sensor_fps` | Frames per second of the full preview |
| `camera.preview_fps` | 5 | 1 to `camera.sensor_fps` | Frames per second of the camera program when it is started without a rate |
| `camera.remote_width` | 424 | 1 to `camera.width` | Pixels. Width of the remote preview |
| `camera.remote_height` | 240 | 1 to `camera.height` | Pixels. Height of the remote preview |
| `camera.remote_fps` | 6 | 1 to `camera.publish_fps` | Frames per second of the remote preview |
| `camera.remote_jpeg_quality` | 76 | 1 to 100 | JPEG quality of the remote preview |
| `arms.baudrate` | 115200 | 1 to 4000000 | Serial speed. It has to match the arm controller |
| `arms.query_interval_s` | 0.5 | 0.05 to 60 | Seconds between two status queries to an arm |
| `arms.feedback_reopen_s` | 15 | 5 to 3600 | Seconds without an answer after which the serial port is opened again, at least two query intervals |
| `telemetry.interval_s` | 2 | 1 to 60 | Seconds between two recorded host samples |
| `telemetry.retention_s` | 2592000 | 60 to 2592000 | Seconds that samples are kept |
| `telemetry.chart_window_s` | 120 | Two intervals to the smaller of `telemetry.page_size` intervals and `telemetry.retention_s` | Seconds that a chart shows |
| `ui.monitor_poll_ms` | 650 | 50 to 3600000 | Milliseconds between two live workcell readings |
| `ui.run_poll_ms` | 750 | 50 to 3600000 | The same for a run that is open on the page |
| `ui.launch_poll_ms` | 2200 | 50 to 3600000 | The same for recent launches and imports |
| `ui.tasks_poll_ms` | 2500 | 50 to 3600000 | The same for tasks and notices |
| `ui.telemetry_poll_ms` | 2000 | 50 to 3600000 | The same for host charts and device readings |
| `ui.calibration_poll_ms` | 30000 | 50 to 3600000 | The same for the camera calibration |
| `ui.insights_poll_ms` | 30000 | 50 to 3600000 | The same for the run insights. It is also the longest wait after failed reads |
| `ui.catalog_poll_ms` | 60000 | 50 to 3600000 | The same for lists that change only through a write in the workbench |
| `ui.request_timeout_ms` | 5000 | 50 to 3600000 | Milliseconds until a read is given up |
| `ui.action_timeout_ms` | 12000 | 50 to 3600000 | Milliseconds until a write is given up |
| `ui.monitor_stale_s` | 4 | 1 to 3600 | Seconds after which a live reading counts as old |
| `ui.monitor_confirmation_samples` | 2 | 1 to 10 | Equal readings in a row before a change of state is announced |
| `ui.history_reconcile_s` | 300 | 5 to 3600 | Seconds after which the run list is compared with the files again |
| `ui.history_page_size` | 8 | 1 to 200 | Rows on one page of a history |
| `ui.catalog_preview_ms` | 30000 | 0 to 300000 | Milliseconds that a stored answer may be shown while a page reads a list again |
| `ui.response_cache_entries` | 48 | 1 to 512 | Answers that the browser keeps |
| `ui.response_cache_bytes` | 8388608 | 1024 to 268435456 | Bytes of all kept answers |
| `ui.response_cache_item_bytes` | 1048576 | 1 to `ui.response_cache_bytes` | Bytes of one kept answer |
| `ui.report_concurrency` | 3 | 1 to 6 | Reports that the browser reads at the same time |
