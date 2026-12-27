# Configure DOZO

Create a private `configs/project/site.local.json` with the setup tool. See `python3 scripts/setup_site.py --help` for fields and examples. Enter your host addresses, browser origins, trusted operator clients, display names and USB identifiers. Public defaults use local addresses. Enroll only the devices you intend to monitor. A physical station needs independently measured calibration for physical coordinates. [Installation](deployment.md)

Change a shipped profile in the checkout and deploy it. A release stops when a shipped profile was edited on the host and names the files to carry over. [Host edits](project-operations.en.md#build-test-and-release)

| Owner | What to configure |
| --- | --- |
| Site | Edit [site YAML](../configs/project/site.example.yaml) or use setup flags. Both publish the same private profile for host identity, HTTPS origins and hardware bindings. [Apply changes](site-setup.en.md) The hosts are named **Simulation Computer** and **Onboard Computer** unless the profile's own `labels.research` or `labels.workcell` names them. A device counts as configured only when `network.workcell.enabled` is true and, for the camera, `camera.serial` is set or, for an arm, `arms.ports` lists it, for example `"arm_A": "/dev/serial/by-id/usb-…"`. The workbench hides unconfigured devices and the gateway refuses to include them. Saved participation choices for them are kept and return once the device is configured. |
| Agentic robotics | The [policy profile](../configs/robot_learning/policies/agentic_robotics/agentic_policy_base/policy.json) selects the decision provider, model and budget. |
| Vision-language-action | [VLA profiles](../configs/robot_learning/policies/vla) define checkpoints and fine-tuning settings. |
| World action models and shared workers | [Training settings](../configs/research/workbench.json) control recipe admission, queue parameters and budgets. |
| Simulation | The [simulation catalog](../configs/simulation/workbench.json) declares supported engine/task/method combinations and allowed model choices. `execution.gpu_index` is the physical card index, as `nvidia-smi` numbers it, for simulation work: scene runs, study runs that need a GPU and world learning campaigns (integer, at least 0, default `0`, for example `1` on a host whose card 0 serves other work). A run is refused while another process computes on that card. `execution.isaac_timeout_s` is the time limit in seconds of a built-in Isaac run (integer, at least 1, default `420`, for example `900` on a slower card). The top-level `mujoco_timeout_s` limits a built-in MuJoCo run in seconds (positive integer, default `420`, for example `900` for slower rendering). Installations and pinned plans without this key use `420` seconds. The loader also accepts the earlier `execution.mujoco_timeout_s` spelling on its own. Move that key to the top level before retaining the catalog across a rollback. Older gateways ignore the top-level limit. New plans pin it under `execution`. The workcell keeps its separate stage limits. DOZO stops a run that takes longer and records it as failed. `execution.seed` is the seed of a launch that names none (integer, at least 0, default `0`). `model_sets.configured` lists model IDs that the methods offer in addition to those of the policy profile (default empty, for example `["your-model-id"]`). Changing these settings affects only runs started afterwards. |
| Research assistant | The [assistant profile](../configs/assistant/assistant.json) accepts integer `schema_version` 1. Every provider in `workspace_defaults.providers` ships with `enabled: false`. An editor turns one on after it is verified: a hosted provider's key listed models, the Local server answers, or a plan is open to the editor's account and signed in on the Simulation Computer. Workspaces that saved a provider as on keep it on. Set the supported stable Node floor with `worker.minimum_node_version` (major.minor.patch, default `22.19.0`, for example `22.23.1`). A site can raise the minimum above the bundled Pi SDK’s floor. An incompatible interpreter makes the worker unavailable. `worker.local_endpoints` lists the http(s) model server URLs a workspace may use (default three loopback servers, for example `http://127.0.0.1:11434/v1`). `worker.plans.claude-code` and `worker.plans.codex` each take a `command` (an executable name searched in `DOZO_RA_TOOL_PATH` when set, else `PATH`, or an absolute path; default `claude` and `codex`) and `accounts` (DOZO account names allowed to use that plan, default empty, for example `["ana"]`). A site administrator opens a plan to further accounts in **Research assistant → Assistant settings → Subscription plans**. The gateway stores that choice in the operator override `configs/assistant/plans.local.json` (an object from `claude-code` or `codex` to a list of account names, for example `{"codex": ["ana"]}`), which releases and backups keep. Each change names the revision the administrator opened, and a stale revision is refused. An account may use a plan when either list names it, and with both lists empty the plan is off. Existing profile lists keep working. Each provider's `known` list records only published model facts: `id`, optional `aliases`, `name`, `window` in tokens or `null`, `efforts` from `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra` and `ultracode`, and `effort_default` or `null`. The gateway refuses a profile with an unknown level, an alias that names another model, or Ultracode or Ultra outside Claude Code and Codex. New workspaces use the profile defaults. Account settings saved with the earlier `thinking` preference read as that effort for each place whose model lists it. `off` reads as `none`, or as the model's lowest level where it lists no `none`. A place whose model lists no such level, or that the registry does not describe, keeps the provider's default. A local key saved before keys named their server stays with the Local server of that time when an editor later moves the workspace's Local server. Each settings save submits the complete values and revision for each changed scope. |

The numerical training service advertises ready execution slots. Idle slots share the supervisor PID. A local queue submission wakes the supervisor after the SQLite commit. The configured idle interval also bounds how long it waits before checking for changes when a notification is unavailable. It starts executors for eligible work. After completing a CPU job, an executor waits for the keep-warm time (default 4 s, set in **Settings → Gateway & nodes**) for nearby submissions and then exits if the queue stays empty.


## What the browser remembers

Below **Home** and **Jobs**, the sidebar groups pages under **Simulation**, **Data & training**, **Evaluation**, **Research**, **Workcell** and **Platform**. Select an item to inspect it and open its details for identifiers, files and provenance. Window positions, visibility and the browser's last selection are operator preferences on the viewing device. A submitted experiment configuration or selected dataset version belongs to its durable server record. Moving a panel or resetting a browser layout does not modify those records.

[Chinese configuration guide](configuration.zh-CN.md) · [Full platform architecture](architecture.en.md)

### Scene policy and notices

Edit `configs/simulation/scene-runtime.json` under `policy`. Every submitted run retains its resolved settings. For example, a 32-step trial uses `"steps": 32`; its duration and scoring become comparable only to runs with appropriate budgets.

| Key | Shipped value | Effect |
| --- | --- | --- |
| task_id (top level) | roarm.sweep-left-return.v1 | Select the implemented sweep generator, prompt and scorer together. Each new task needs its own registered binding. |
| steps | 16 | Maximum decisions in this fixed-length rollout; each consumes a new native RGB image. |
| timeout_s | 600 | Total wall-clock budget for a policy run, in seconds. |
| response_timeout_s | 210 | Maximum seconds to wait for one inference, including initial model startup. |
| max_translation_m | 0.025 | Clip the norm of a single requested translation to 2.5 cm. |
| max_rotation_rad | 0.15 | Clip each requested rotation vector to a maximum norm of 0.15 radians. |
| max_joint_step_rad | 0.18 | Limit each arm joint's update in one decision before applying mechanical bounds. |
| orientation_weight_m | 0.12 | Lever arm weighting angular error against positional error in the inverse kinematics objective. |
| ik_damping_m | 0.008 | Stabilize the inverse kinematics solve near a singularity. A larger value reduces joint changes. |
| left_excursion_min_m | 0.015 | Require at least 15 mm of positive lateral travel relative to the initial arm heading. |
| return_error_max_m | 0.008 | Require the final tool position to be within 8 mm of its initial world position. |

Under `ui` in `configs/project/site.json`, `notice_duration_ms: 6000` gives each upper-right notification six seconds of visible time. The range is 1000–3600000 ms. `notice_stack_limit: 3` retains the three newest notifications (allowed 1–10). Hover or keyboard focus pauses the countdown. Choose checkpoint, benchmark and device notices for this browser under **This browser** on the **Notifications** page; finished runs, machines and review requests follow each account's [notification preferences](#notification-settings). `monitor_stale_s: 4` is the telemetry freshness threshold. [Project operations](project-operations.en.md)

The top-level `container_cleanup` settings govern Isaac teardown after a worker failure. `command_timeout_s: 20` allows 20 seconds per removal attempt and `retry_delay_s: 2` waits two seconds before retrying if Docker is unavailable. The guardian retains the GPU lease until that run’s container is gone. The same settings apply when a built-in Isaac grasp or workcell run fails or exceeds its time limit. DOZO removes the container `dozo-<run-id>` first, then seals the run record and releases the GPU. A run that fails before Docker creates its container ends at once, even if Docker is unavailable.

Under `spatial_reference` in `configs/project/site.json`, `base_spacing_m: 0.3` spaces the optional estimated arm bases 30 cm apart. `base_center_y_m: 0.0` places their midpoint at the tabletop origin. Both values use meters. Spacing must be positive and the center offset may be any finite number. For example, `base_center_y_m: -0.1` shifts the midpoint 10 cm along negative Y. Both values are display assumptions for the estimated-base layer. Calibrated overlays use the measured rigid transforms.

In `configs/simulation/reconstruction.json`, `min_heldout_iou` (default `0.65`) is the least overlap of the reconstructed surface with the object in every withheld view. `min_heldout_proxy_iou` (default `0.70`) is the same limit for the cuboid that the engines use for contacts. Both are fractions between 0 and 1. In simulated captures with depth, the cuboid of a 20 mm cube reached 0.94 to 0.98 when the cube was aligned with the board, about 0.78 at 10 degrees and at most 0.67 at 20 degrees. At 20 degrees the arm could grasp the cuboid but not the cube. Raise the limit, for example to `0.80`, for objects that need a tighter fit. The shipped example reaches 0.76, so a policy study refuses it above that value. A stored reconstruction keeps the limit it was made with. One from before this setting is judged with the current value when a new policy study uses it. [Capture instructions](photo-reconstruction.en.md)

The other limits of that file bound one reconstruction. The gateway reads them for each request and refuses a file with a missing value or one outside its range. For example, set `max_extent_m` to `1.0` on a bench where no object is larger than one meter. A stored reconstruction keeps the limits that it was made with.

| Limit | Default | Range | What it bounds |
| --- | --- | --- | --- |
| `max_request_bytes` | 16777216 | 1048576 to 268435456 | Bytes of one upload |
| `max_total_pixels` | 10000000 | 65536 to 100000000 | Pixels of all photos together |
| `max_view_pixels` | 2097152 | 4096 to 33554432 | Pixels of one photo |
| `max_views` | 24 | 3 to 200 | Photos, the withheld ones included |
| `max_objects` | 8 | 1 to 64 | Objects of one scene |
| `max_voxels` | 350000 | 1000 to 8000000 | Cells of the search volume of one object |
| `max_extent_m` | 5.0 | 0.01 to 50 | Meters. Longest side of a search volume and its distance from the origin on each axis |
| `min_voxel_m` | 0.0005 | 0.0001 to 0.1 | Meters. Smallest cell size that a request may ask for |
| `min_camera_separation_m` | 0.005 | 0 to 1 | Meters. Closer camera positions count as one view and are refused |
| `min_axis_sine` | 0.12 | 0 to 1 | Sine of the largest angle between two fitting views, seen from the object. 0.12 is about 7 degrees |
| `depth_tolerance_m` | 0.002 | 0 to 0.1 | Meters that a cell may lie in front of the measured surface, in addition to one cell |
| `max_holdout_depth_mae_m` | 0.008 | 0 to 0.1 | Meters. Mean depth error in a withheld view above which the reconstruction fails |
| `depth_proxy_tail_fraction` | 0.01 | 0 to 0.25 | Share of depth points that the cuboid leaves out at each end of an axis |
| `min_component_fraction` | 0.02 | 0 to 1 | Separate parts smaller than this share of the largest part are dropped |
| `max_board_reprojection_px` | 2.0 | 0.1 to 20 | Pixels. Largest reprojection error of the calibration board in a photo |
| `max_surface_faces` | 160000 | 1000 to 2000000 | Faces of the exported mesh |
| `camera_prepare_deadline_s` | 60 | 1 to 3600 | Seconds to find the board in the uploaded photos |

## Inspect recorded host telemetry

Telemetry responses use the current site display name in `host`. Set `labels.research` or `labels.workcell` to a single line of 1–80 printable characters, for example `Training server`. Renaming a host leaves recorded samples and device IDs unchanged. The Simulation Computer card shows utilization, networking, disk throughput and free storage. When a workcell is configured, its charts read its own archive. Select **History**, choose a date and time in the Settings time zone, then **Show** to inspect the window ending at that time. The arrow buttons move by one configured chart window. Each chart restores recent observations when you reload. Gaps indicate missing readings or time when the recorder was stopped.

The **Hardware status** summary in the sidebar, **Hardware → Status** and the workcell **Status** panel show the last successful feedback time. Machines take their state from their compute report and devices from the Onboard Computer telemetry, so every page shows the same state for the same host. A failed telemetry read is retried with growing intervals up to `ui.insights_poll_ms`, and charts say **Telemetry unavailable · retrying** meanwhile. **State since** is the first continuous observation of the current state. A recorder outage displays **Stale** and the last known observation time. Gaps break continuity when recording resumes. A dash means the recorder has no timestamp for that device. Open a device’s **History** to review its timestamped state changes. **Collection resumed** records the first observation after a collection gap, and the **Disconnected** row below it spans the time without observations. Both the journal and host samples follow the same retention period.

Each machine stores its archive at `var/telemetry/observations.sqlite3` under its local runtime root. The Jetson task feed and the research preview service each own their writer. On a Jetson upgrade, install the shipped `environment/dozo-camera.service` and `environment/dozo-task-feed.service` to `/etc/systemd/system/`, run `sudo systemctl daemon-reload` and restart `dozo-camera` and `dozo-task-feed`. The two services share the folder `/run/dozo-workbench`. With both units installed it stays in place when one of them stops. The write permission of the task feed is limited to the new archive directory within the protected filesystem. The index of recorded tasks, `task-index.sqlite`, is kept there too. It is rebuilt from the task records when it is missing. Sampling begins with service startup and continues with all browsers closed. The first installation starts a new archive. SQLite commits each measurement with its device states in one transaction. The last known device timestamps survive expiration of raw samples.

On the signed-in research host origin, read `GET /api/telemetry` for Jetson measurements or `GET /api/sim/telemetry` for research host measurements. Query `?seconds=3600&before=1795600000` for an hour ending at that Unix timestamp. With `has_more: true`, repeat with the same `before` and `seconds` plus `after=<last sample time>`. Use `?status_only=1` to retrieve current recorded device states. For journal entries request `?device=arm_B&limit=8` on Jetson or `?device=research&limit=8` on the research host. To read the next older page, append `before=<oldest event time>`. Sampling gaps remain absent and unavailable numeric measurements are JSON `null`.

## Workspace resource storage

The research host keeps workspace grants, uploaded files and resource-management events in `var/dozo/access/resources.sqlite3`. Back up this database with the account directory and native archives. Use a SQLite online backup or stop the service before copying a live database with WAL files. Administrator assignment of a historical dataset or checkpoint requires its input records to belong to the target workspace first. An archived upload still counts toward its workspace quota. Administrators can permanently delete an archived upload to release that space.

The following settings are in [resource-access.json](../configs/project/resource-access.json). Deploy the profile to both services and restart them to pick up edits.

| Setting | Default | Effect and example |
| --- | ---: | --- |
| `inventory_page_size` | 100 | Up to 100 resources per result page. Change to 50 to show 50 at a time. The administrator's resource audit uses the same limit for recent events. |
| `max_upload_bytes` | 16777216 | Maximum bytes per uploaded file. The default accepts a 12 MiB file. |
| `workspace_storage_bytes` | 1073741824 | Total uploaded bytes per workspace. A workspace with 1 GiB of archived and active uploads must release space before accepting more bytes. |
| `workspace_file_limit` | 10000 | Maximum number of uploaded files per workspace, including empty and archived files. |
| `max_parallel_uploads` | 4 | Maximum simultaneous uploads handled by one research service process. The fifth concurrent transfer receives a busy response and can retry. |

The online asset catalog uses the lab's shared publisher models. Administrators install or register packages there. Each workspace owns its saved scenes, simulations, training runs, dataset versions and uploaded files. Archiving a resource changes its visibility. Existing authorized versions retain the bytes they pinned when created.

Administrators can transfer uploaded files between workspaces if the destination has enough free quota. The file keeps its ID and its download permission changes immediately. Native experiments stay in their assigned workspace to preserve their input and checkpoint references. A workspace can retire once it owns no active or archived resources. Retiring it reserves its ID.

Retirement also checks the workspace study registry, runs, sweeps and RSI lines. A queued run, an archived study or a line from a disabled RSI installation still belongs to the workspace. Saved simulation templates, world studies, world families, calibration fits, Arena leaderboards, papers, submissions and evidence also keep it active. So do registered foundation datasets, adapter versions, wheel sets and Hugging Face imports. Remove the adapter versions, wheel sets and imports first. Wait for any Arena source reads to finish. If retirement finishes before the gateway saves a new record, the gateway declines the submission. A failed retirement leaves membership and running jobs intact.

### Sign-in and listener policy

A fresh gateway reserves the administrator ID. Set its password on the host console before first sign-in. Existing installations retain saved accounts, factors and the configured policy for legacy device-bound credentials. Administrators manage that policy in **Settings → Sign-in policy**. Each account enrolls a second factor on **Account & access**. [Site setup](site-setup.en.md)

| Settings | Shipped values and effect |
| --- | --- |
| `factory_login_mode` | `operator_device` by default. `operator_or_authenticator` permits an existing legacy factory credential on other devices with the account’s enrolled authenticator or an unused recovery code. |
| `password_min_chars`, `password_max_chars` | 15 and 128 characters for new or changed passwords. |
| `pbkdf2_iterations` | 600000 rounds of salted PBKDF2-HMAC-SHA256 per password. Successful legacy logins upgrade weaker stored hashes. |
| `session_lifetime_s`, `remember_lifetime_s`, `session_idle_s` | 43200, 2592000 and 3600 seconds. A remembered session can expire after one idle hour. |
| `max_sessions_per_account` | 8 sessions per account. Issuing another retires an older session. |
| `login_window_s`, `login_account_attempts`, `login_client_attempts` | Within 900 seconds, the limits are 8 failed attempts per account and 30 per connecting client. A correct password followed by a request for a verification code counts only toward the client limit. Attempts on an account count from every client. Once a limit is reached, the correct password is refused too, until the oldest counted attempt leaves the window. Sessions that are already open keep working. Users behind one proxy or tunnel arrive from one address and share the client limit. |
| `audit_retention_days` | Retain account and sign-in events for 90 days. |
| `mfa_enrollment_s`, `recovery_code_count` | Complete enrollment within 600 seconds. Each enrollment issues 8 single-use recovery codes. |
| `http_max_connections`, `http_read_timeout_s` | Each listener admits up to 256 simultaneous connections (8–512) and closes an idle socket after 30 seconds (5–300). The research gateway reuses HTTP/1.1 connections for bodyless GET and HEAD requests with a known response boundary. Each idle connection still occupies one slot. At capacity the gateway closes new connections before selecting a protocol. Clients should retry with backoff. The new default takes effect on the next release without migration. Explicit site overrides remain in effect. |
| `http_header_timeout_s`, `http_max_pending_per_client` | Each request line and its headers must arrive within 10 seconds in total (2–120). On a reused connection this deadline starts with the first byte of the next request. A request without a valid session or machine key, such as sign-in, gets the same time again for its body. One client address can hold up to 32 pending connections (6–512), counting unfinished headers, these anonymous bodies and connections waiting for the next request. The gateway keeps at most half this limit idle per address (16 by default). It refuses new connections from that address while the pending limit is full. Users behind a proxy or tunnel share a limit. For example, allow 64 pending connections for five browsers sharing an address. Keep this below `http_max_connections` to leave room for other clients. |

### Gateway certificate

`configs/project/ingress.json` holds the certificate settings of the gateway. All four periods are whole days and must satisfy 0 < `renew_before_days` < `server_validity_days` < `issuer_validity_days` < `root_validity_days` <= 7300. Change them in the checkout and deploy. A changed period applies to certificates issued from then on. [HTTPS gateway](gateway-https.en.md)

| Key | Default | Effect |
| --- | --- | --- |
| `server_validity_days` | 180 | Validity of the gateway certificate in `release_ca` mode. Only a deployment renews it, so set a longer period, for example `390`, on a host that is deployed about once a year. |
| `renew_before_days` | 21 | A new release always gets a new certificate. A repeated deployment of the installed release issues one only when the current certificate ends within this time or when the hosts of the approved browser origins have changed. A gateway that starts within it writes a warning to its log, in `provided_tls` mode too. |
| `issuer_validity_days` | 396 | Validity of the CA certificate that each release receives to sign its gateway certificate. A deployment stops when the root ends sooner than this. |
| `root_validity_days` | 3650 | Validity of the laboratory root CA that clients trust. It is created once, on the first deployment, so a later change does not alter it. |

## Component admission and monitoring

The `arms.supply_voltage_range_v` pair specifies the lower and upper rated supply voltage used for the workbench status. The RoArm-M3 profile uses [7, 12.6] V. The `ui.monitor_confirmation_samples` count defaults to 2. An outage requires that many consecutive expired checks; recovery requires advancing fresh samples. Hugging Face import limits, inference runtimes and external sensor limits each have a site-wide profile. [Integration setup](integrations.en.md)

### Run history indexing

The gateway watches simulation archives and the top-level run logs. The history panel polls at `ui.library_poll_ms` (30000 ms). `ui.history_reconcile_s` (300 seconds) controls a full reconciliation to recover missed filesystem events. Unchanged requests reuse a revision scoped to the signed-in user and workspace. Integrations can request `GET /api/runs/library?limit=25`, pass back the returned `next_cursor`, and restart pagination when a changed scope or revision invalidates that cursor.


<a id="hardware-library-settings"></a>

## Hardware library settings

The research gateway reads `configs/project/hardware-library.json` when it first serves the library. Restart the gateway to apply a change. Limits apply to new uploads and imports. Stored packages and library entries are unaffected.

| Parameters | Defaults and example |
| --- | --- |
| `upload_bytes` | 134,217,728 bytes (128 MB) for one uploaded .zip. The site-wide `max_upload_bytes` does not apply to this route. |
| `package_bytes`, `package_files` | An unpacked package holds at most 268,435,456 bytes and 2,000 files. A six-joint arm with STL meshes is typically 2 to 20 MB and under 20 files. |
| `import_files` | One import from a linked source copies at most 400 supported files from the chosen folder. Choose the root for a small single-model repository. |
| `draft_retention_s`, `draft_sweep_s` | Positive integer seconds. Never-saved uploads expire after 86,400 seconds (24 hours). The gateway checks every 3,600 seconds and after library writes. For a three-day review window use 259,200. The cleanup preserves every package ever bound to a model revision. Administrators can inspect drafts and retained versions at `GET /api/hardware/library/packages`. The `unclassified` list identifies files without a lifecycle record, including pre-upgrade packages. Cleanup preserves these files for manual review. |
| `network_timeout_s`, `max_metadata_bytes` | Each GitHub or Hugging Face request has 30 seconds. A repository file listing may be up to 16,777,216 bytes. |
| `kinds` | The types offered for each hardware category. The keys must equal the categories in `web/hardware_registry.py`, for example `"Camera": ["Depth camera", "RGB camera", "Event camera"]`. Removing a type leaves saved entries unchanged; edit them to choose a listed type. |
| `file_suffixes` | File types accepted in a package, such as `.urdf`, `.stl`, `.dae`, `.glb` and `.usd`. LICENSE, NOTICE and README files are always accepted. Executable code is never accepted. |
| `suggested_sources` | One-click links on the Sources tab, each with `kind` (`github` or `huggingface`), `repository`, `label` and `formats`. Prefix a Hugging Face dataset with `datasets/` in a manual link. The first GitHub entry is offered as **Link …** when **Add to library** finds no public library. |
| `catalog_sections` | Maps each gallery group in a linked library's README to a category and type, as `[category, type or null]`. The category must be one of the library categories and the type one of its `kinds` or `null`. Default covers every MuJoCo Menagerie group, for example `"Arms": ["Robot arm", "Arm"]` and `"End-effectors": ["Gripper", null]`. A model under an unmapped group keeps an empty category and type, and the editor chooses them. |
| `makers` | Maps a model folder prefix to the maker's name, single-line text up to 80 characters. The prefix matches the whole folder or the part before an underscore, and the longest match wins, for example `"universal_robots": "Universal Robots"` names `universal_robots_ur5e`. An unmatched folder leaves the maker empty. |

Packages are stored in `var/dozo/hardware/packages/<sha256>` and source file listings, cached per commit, in `var/dozo/hardware/sources`. Parsed galleries are cached per commit in `var/dozo/hardware/catalogs`, and gallery pictures, at most 2 MiB each, by their pinned digest in `var/dozo/hardware/images`. After a gateway restart, a change of `catalog_sections` or `makers` applies to every gallery; saved library entries keep their values. Library entries live in the accounts database next to the hardware registry. [Using the library](handbook/workcell.en.md#keep-a-hardware-library)

<a id="compute-settings"></a>

## Compute settings

The research gateway reads `configs/project/compute.json` and the operator override `configs/project/compute.local.json` on each use, so a change applies to the next request; `history_minutes` applies to a machine's history after a gateway restart. Platform administrators change `night_window` and `scheduled` on **Compute → Placement rules**. The gateway validates the result, compares the revision the editor opened and replaces `compute.local.json` atomically with only the differences from `compute.json`. Releases and backups keep that file. Registered machines, their keys and rules, and the GPU-hour ledger are kept in `var/dozo/compute/registry.sqlite3`; changing a setting keeps them. [Monitor compute and add machines](compute.en.md)

| Parameters | Defaults and example |
| --- | --- |
| `heartbeat_s` | Seconds between agent reports and Simulation Computer readings. Default 2. Agents read the value from each reply, so a change reaches them without reinstalling. A machine's **Live** charts read again at this interval, at least every 2 s, and draw each report of the last five minutes. |
| `offline_after_s` | Seconds without a report before a machine shows **Not answering**. Default 60. |
| `join_code_ttl_s` | Lifetime of a join code in seconds. Default 900 (15 minutes). A code works once. |
| `history_minutes` | Per-minute history kept in memory for each machine. Default 1440 (one day). |
| `max_machines`, `max_request_bytes`, `max_processes` | At most 32 registered machines, 65 536 bytes per agent request and 64 GPU processes per report. |
| `recent_jobs_h` | Hours a finished job stays in **Queue**. Default 24. |
| `job_silence_s` | Seconds a study run placed on a registered machine may go without a report before it ends as `supervisor_lost`. Default 120. Applies to runs placed after the change. |
| `max_upload_bytes` | Largest single file an agent may upload from a placed study run. Default 4 294 967 296 (4 GiB). |
| `scheduled` | Kinds of work DOZO places on registered machines. Default `["studies"]`. Only `studies` can be scheduled; `[]` keeps studies on the Simulation Computer. Other kinds in `accepts` are recorded for planning. Editable on **Placement rules**. |
| `night_window` | When **Nights and weekends** machines take new runs, in the gateway's local time. Default `{"start_hour": 20, "end_hour": 8, "weekends": true}`, which spans midnight. Hours are 0 to 23 and differ. Runs already placed continue outside the window. Editable on **Placement rules**; for example `{"start_hour": 19, "end_hour": 7, "weekends": false}` opens 19:00–07:00 every day and not all weekend. |
| `usage_retention_days` | Days of GPU-hour records kept for **Usage**. Default 400. Each accounting pass removes runs that ended before the retention; lowering it removes older records on the next minute. **Usage** shows at most 30 days. |
| `local_disks` | Paths whose disk use the Simulation Computer reports, for example `["/", "/lab"]`. The filesystem that holds the DOZO data root is always reported first, and paths on the same filesystem are reported once. |
| `kinds`, `accepts` | **Machine label and limits** lists the hardware labels from `kinds`. **Work** lists the tasks from `accepts`. The label alone grants no scheduling or device access. |

<a id="notification-settings"></a>

## Notification settings

The research gateway reads `configs/project/notifications.json` when it starts and when a notification is recorded. Restart the gateway to apply a change to `watch_s`. Notifications, read state and each account's preferences are kept in `var/dozo/notifications/notifications.sqlite3`; changing a setting keeps them, and a saved account preference is never replaced by a new default. [Follow notifications](handbook/workspace.en.md#follow-notifications)

| Parameters | Defaults and example |
| --- | --- |
| `max_events_per_workspace` | The newest notifications kept for each workspace, and for platform events about machines. Default 500. Older ones are removed when a new one arrives. For a lab with many short sweeps, 2000 keeps a few weeks. |
| `max_age_days` | Days a notification is kept. Default 30, at least 2. A transition is never announced twice while its record is younger than this. |
| `page_size` | Most notifications one list read returns. Default 100. |
| `watch_s` | Seconds between the gateway's checks for ended training runs and machines that stopped answering or came back. Default 10. A machine counts as silent after `offline_after_s` in [Compute settings](#compute-settings). |
| `defaults` | Preferences of an account that has not saved its own. `kinds` sets `app` (a notice while the workbench is open) and `browser` (a system notification while its tab is in the background) for `finished`, `failed`, `machine` and `review`. `quiet_hours` sets `enabled`, `start` and `end` as `HH:MM` in UTC, for example `{"enabled": true, "start": "22:00", "end": "07:00"}`. During quiet hours only failures and silent machines notify. |

<a id="arena-import-settings"></a>

## Research assistant limits

The gateway reads `configs/assistant/assistant.json` when it starts, and it refuses a file in which a number under `worker` is missing or outside its range. For example, `worker.approval_timeout_s: 600` lets a request for approval wait ten minutes. The values under `workspace_defaults` and `personal_defaults` apply to workspaces and accounts that have not saved their own settings. Saved settings stay as they are.

| Setting | Default | Range | Meaning |
| --- | --- | --- | --- |
| `worker.approval_timeout_s` | 1800 | 1 to 86400 | Seconds that a tool call waits for the member's answer. After that it counts as denied |
| `worker.turn_timeout_s` | 3600 | 1 to 86400 | Seconds that one turn may take, the time spent waiting for approvals included |
| `worker.text_artifact_bytes` | 24576 | 1024 to 1048576 | Bytes of a workspace text file that the assistant can read or write |
| `worker.catalog_refresh_s` | 86400 | 60 to 2592000 | Seconds until a provider's model list is read again |
| `worker.catalog_retry_s` | 300 | 1 to 86400 | Seconds until a failed read is repeated. The wait doubles with each failure, up to `worker.catalog_refresh_s` |
| `worker.catalog_scan_s` | 60 | 1 to 3600 | Seconds between two checks for model lists that are due |
| `workspace_defaults.limits.max_steps` | 40 | 1 to 200 | Steps of one task |
| `workspace_defaults.limits.spend_per_day_usd` | 20 | 0 to 1000 | US dollars that a member may spend in the workspace per UTC day. 0 sets no limit |
| `workspace_defaults.limits.tasks_at_once` | 2 | 1 to 8 | Turns that a member may run at the same time |
| `personal_defaults.max_output_tokens` | 8192 | 256 to 64000 | Tokens of one answer |
| `personal_defaults.retention_days` | 180 | 30, 180 or 0 | Days that a conversation is kept after its last change. Pinned conversations stay. 0 keeps every conversation |

## Arena import settings

The research gateway reads `configs/model_arena/imports.json` at startup. The numbers are positive integers. Limits apply to new requests. Reducing a quota leaves stored boards and snapshot bytes intact.

| Parameters | Defaults and example |
| --- | --- |
| `max_request_bytes`, `remote_bytes`, `upload_bytes`, `upload_pdf_bytes` | Up to 524,288 bytes for an import form, 1,048,576 bytes for a downloaded source, 65,536 bytes for an uploaded UTF-8 document and 8,388,608 bytes for an uploaded PDF. The envelope includes field names and model mappings. |
| `request_timeout_seconds`, `redirects`, `concurrent_fetches` | A 12-second network budget, at most 3 redirects and 4 simultaneous publisher fetches per gateway process. If all four slots are busy, retry when a download finishes. |
| `max_rows`, `max_columns` | Up to 1,000 model entries and 80 publisher fields per source. Choose one model column and one score column for each board. |
| `preview_seconds`, `previews_per_workspace` | A preview remains available for 900 seconds. Up to 12 previews per workspace are retained. Preview again after expiry. |
| `paper_bytes`, `paper_timeout_seconds`, `paper_pages` | An arXiv HTML page or a PDF may be up to 67,108,864 bytes, downloaded within 60 seconds. A PDF may have up to 80 pages. For example, the OpenVLA-OFT PDF is about 27 MB and its HTML version about 320 KB. Reading PDFs needs PyMuPDF on the research host. |
| `paper_parse_seconds`, `paper_worker_bytes`, `paper_output_bytes`, `concurrent_paper_reads`, `paper_preview_pixels` | A separate process parses each PDF, for a board import and when the research assistant reads a paper. It gets 60 seconds, 1,610,612,736 bytes of address space (enforced on Linux) and 8,388,608 bytes of extracted content. The gateway runs 2 of these processes at a time. Another read waits up to `request_timeout_seconds` and then asks for a retry. The picture of a table in the import review has at most 2,000,000 pixels. |
| `papers_per_workspace`, `job_history_per_workspace` | A workspace archives up to 128 papers, together within `snapshot_bytes_per_workspace`. It keeps its 12 most recent imports. A new import is refused while 12 are waiting or being read. |
| `boards_per_workspace`, `snapshot_bytes_per_workspace` | 36 saved boards and 536,870,912 bytes of source history per workspace, enough for several paper PDFs. Refreshes reuse identical source bytes within a board. Existing boards are unaffected by the larger quota. When space runs low, each board keeps its current source and its latest archived copy, even if they differ. The oldest remaining snapshots expire first. If the protected copies leave too little space, scores still refresh and the board shows an archive warning. |
| `agent_token_hours`, `agent_tokens_per_workspace` | The credential of an external evaluator is valid for 168 hours. A workspace has at most 24 valid credentials. |
| `agent_submissions_per_workspace`, `agent_inbox_page_size` | A workspace holds up to 2,000 submissions, rejected ones included. The review inbox loads 40 at a time. |
| `agent_artifact_bytes`, `agent_artifacts_per_workspace`, `agent_artifact_expiry_hours` | An evidence file has up to 8,388,608 bytes. Pending and accepted submissions of external evaluators may use up to 256 evidence files per workspace. A rejected submission gives its place back and keeps its evidence. An uploaded file that no submission names is deleted after 168 hours, when the workspace receives another upload. |
| `external_suites` | The evaluation suites that accept results of external evaluators, each the name of a file in `configs/evaluation` whose `kind` is `simulation`. Default `["libero-spatial-smoke"]`. |
| `example` | Prefills the import form. Set a public `source_url`, `label`, protocol description, source `model_column` and `score_column`, metric label, unit and `higher_is_better`. For the LIBERO Space the columns are `Model` and `Average`, the unit is `fraction`, and the direction is `true`. |

The gateway stores preferences in `var/dozo/arena/preferences.sqlite3` and imported source history in `var/dozo/arena/leaderboards.sqlite3`. [Matrix and import workflows](workbench.en.md#model-arena)

In `configs/model_arena/matrix.json`, `local_snapshot_seconds` (default 30) and `source_refresh_seconds` (default 86400) are positive intervals in seconds for the native evaluation index and registered source checks. For example, 3600 schedules hourly source checks. `tracked_models` adds registry IDs to the default list, initially `openvla`. `default_benchmarks` lists the benchmarks that the matrix shows in a workspace that has not chosen its own (default `["robodojo-sim", "robodojo-real", "libero", "robocasa"]`). Each ID must name a registered benchmark. A gateway restart applies interval changes and retains saved results and account preferences.

### Workspace simulation templates

In the sidebar, open **Scene editor**, place the assets, save the scene and choose the engine and run mode. Under **Save as a workspace task template**, name the composition. A physics preview can score the final world X, Y or Z coordinate of a chosen dynamic box against a range in meters. Demonstrations, controls and policy tests use their registered task and robot. Launch the saved task from Simulation. A host without MuJoCo Studio can save a MuJoCo template. Enable Studio to launch or repeat it. Saving the same name creates a revision. **Repeat original template revision** reuses the archived scene, experiment settings and goal. The built-in grasp and camera examples remain available under **Built-in example tasks**. Choose **Open saved composition** to review or edit its engine, placements and position goal in the Scene editor.

To copy a built-in example, select its method and model under **Built-in example tasks**, enter a workspace name, then choose **Save example template**. The MuJoCo example also accepts a seed. Saved examples share the workspace template list. An example saved before a vision model is installed can be reopened and versioned once the model is available. Camera examples use the existing workcell admission checks.

Under Settings → Research defaults, workspace editors can set the numerical training recipe, epochs and learning rates for training and fine-tuning. Empty fields inherit the site values. A stale edit is rejected. Site maxima still apply. Other workspaces and existing jobs keep their own settings.

The numerical training form starts with the effective workspace values. A launch records the site revision, workspace revision, submitted overrides and effective hyperparameters. API clients may send a previously recorded `workspace_revision` to `POST /api/training/jobs` along with the original dataset, recipe and overrides. A repeated request ID returns its original job. Use a fresh request ID for a new execution.

In Settings → Gateway & nodes, administrators set the research node idle policy for all its workspaces. A CPU worker reads its keep-warm duration after each completed CPU job (default 4 s, zero retires immediately). A new Studio child reads its idle timeout (default 60 s, minimum 1 s). Initial browser startup gets at least 60 s to connect. A connected viewer keeps the renderer alive. After retirement the listener can start a new child. Both timers accept up to 86400 s. The node stores only these timers in `var/node-reclamation.json`. Unsaved timers belong to the draft of the Settings window: **Save all changes** saves them, and closing asks first. If the site defaults changed elsewhere, the save is refused. Choose **Reload shared defaults** and save again. The typed timers stay.
