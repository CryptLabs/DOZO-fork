# DOZO workbench

Sign in at the HTTPS entry for your Simulation Computer. **Simulation** launches experiments, **Run history** keeps their records, **Data & training** manages datasets, annotations and models, and **Spatial** displays enrolled devices. Configure host identity, hardware and access for your own installation. [Install the platform](deployment.md) · [Configure the site](configuration.en.md)

## Terms

The workbench, its messages and this manual use one name for each thing.

| Name | Meaning |
| --- | --- |
| **Simulation Computer** | The GPU computer that serves the workbench, accounts, simulation and training. |
| **Onboard Computer** | The computer in the workcell that runs the cameras and arms. |
| **Scene editor** | The page where you build, save and run a scene. |
| **World transfer** | The page that carries a captured workcell into simulation and back to a physical trial. |
| **Import from Hugging Face** | The action under **Integrations → Hugging Face imports** that downloads a pinned model or dataset. |
| **Simulation run** | One run of a built-in task, listed under **Run history**. A run from the Scene editor is a **scene recording**. |
| **Completed** | A run finished normally. |
| **Succeeded** | An evaluation or operation succeeded. |
| **Training run** | One run under **Data & training → Manage runs** that produces a checkpoint. |
| **Evaluation** | A benchmark run of a checkpoint, started with **Run benchmark**. |
| **Job** | Any simulation run, scene recording, training run or evaluation. **Jobs** lists the newest of them, and machines take jobs. |
| **Device** | A camera, arm or sensor, registered under **Hardware → Devices**. |
| **Machine** | A computer that runs jobs, listed under **Compute**. |
| **Hardware status** | The state of every machine and device, on **Hardware → Status** and in the sidebar summary. |
| **Assistant** | The research assistant, on the **Research assistant** page and in its floating window. |

## Find a page

Use the sidebar or the phone’s **Menu** to switch pages in **Simulation**, **Data & training**, **Evaluation**, **Research**, **Workcell** and **Platform**. Under **Simulation**, choose **Simulation** for built-in tasks, [Scene editor](/workbench/?studio=scene#simulation) to build a scene or **Run history** to review results.

On a phone, **Home** and **Jobs** have shortcuts along the bottom. **Assistant** and **Status** appear when available to your account. Open **Menu** to see all pages. On desktop, open the account menu for **Getting started**. Existing bookmarks keep their destinations.

On **Home**, datasets, checkpoints and notifications refresh every 60 seconds by default. The interval drops to 30 seconds when **Running work** or **Machines** detects an active job. A layout without either widget keeps the 60-second interval. A new notification observed by the bell also refreshes the notification list. These are the default intervals.

With default settings, the collapsed device summary refreshes every 15 seconds. Opening the status panel or a live view requests the faster two-second updates. Readers share the fastest requested interval. On **Monitoring**, expand a device to inspect its charts. **Not reporting** lists devices without recent measurements and shows the last sample time when known.

Use **Search** in the top bar or press **⌘K** on macOS or **Ctrl+K** on Windows and Linux. Type part of a page or section name, such as `training metrics`, `scene editor`, `scene recordings`, `archive`, `OpenVLA`, `SimReady` or `devices`. Pages come first. After them, search lists records you can open by name or ID: checkpoints, training runs, simulation runs, datasets, studies, scenes, scene recordings, devices, machines, arena models, RSI lines and adapters, plus accounts and workspaces for administrators. With the search box empty, **Recent** shows up to five previously opened records still visible to this account in the current workspace. It shows up to five records of each kind and covers the newest 500 simulation runs. Search reads each list once when it opens, so a record created afterwards appears the next time you open it. When a list cannot be read, a line names the records that could not be searched. Close search and open it again to retry. A record opens on its own page, or on its list when the page has no direct link, as for a device. Use the arrow keys and Enter to open a result, or Escape to close search. Results reflect the current installation and workspace access. Press **?** outside a text field for the keyboard shortcuts. Press Tab once on a new page and choose **Skip to content** to move past the navigation.

The **Training** overview holds the run cards, benchmarks and training curves on one page. Switching to **Manage runs** and back keeps the selected training run and comparison. **Annotation** and **Augmentation** keep the selected dataset version. To pick another version, use the version selector or return to **Datasets**.

If you belong to multiple workspaces, switch between them in the top bar on desktop or under **Menu** on a phone. The bell's name includes the unread count and opens notifications. The account initials open a menu with **Account & access**, **Settings**, **User guide**, **Getting started** and, apart from them, **Sign out**. On a phone these entries are at the end of **Menu**. The sidebar footer shows the hardware status of machines and devices. The assistant opens in a separate window within the workbench.

Move over a plot to inspect values. Monitoring panels show the metric first and identify the machine below it. CPU, GPU and memory traces keep their colors across overview and detail panels. On compact plots, click or tap to pin a reading and press Escape to clear it. In a recorded episode, click or drag across a signal lane to seek to a frame. Toggle series in a line chart using its interactive legend.

The workbench scales text, icons, controls and plots together to fit the window. For a closer view, use your browser’s zoom controls. On phones, **Menu** opens all pages and the chat bubble in **Research assistant** opens **Conversations**.

From **Home**, choose a research shortcut to enter a module directly. When nothing runs or waits, **Running work** says so in one line and **Open Jobs** opens the job list of the workspace.

**Jobs** shows up to 100 matching simulation runs, scene recordings, training runs and evaluations in the current workspace, newest first. Search by name, ID or owner, or filter by type, status and machine. When a matching compute record is visible, the row also shows its machine, queue position or progress, and duration when known. A dash indicates an unavailable value. Open a row for its source record. By default, active training and evaluation lists refresh every 2.5 seconds and active recording lists every 30 seconds. These lists fall back to 60 seconds when idle. Simulation history refreshes every 30 seconds. For older records, open **Run history**, **Manage runs** or **Benchmarks**. Losing workspace access clears the list.

When you open **Evaluation → Compare checkpoints** without selecting checkpoints, DOZO prefers a pair with results from the same verified evaluation protocol. An explicit selection or saved link takes precedence.

## First simulation

Workspace editors can select **Home → Build a scene**, or **Getting started → Simulation → Scene editor**. In the [scene editor](scene-studio.en.md), place a robot and select **Save scene**. Use **Set up a demonstration** to jump to the recording controls. Check the engine, task and robot, then click **Run simulation**. Opening the controls leaves the scene idle.

From **Compute**, choose **Check recipe readiness** to see which training recipes the Simulation Computer can run and what each needs. **Data & training → Manage runs** links to dataset preparation, scene recordings and foundation model setup. Use **OpenVLA setup guide** for the installation commands. Each numerical recipe opens **Datasets** with its input channel selected. Choose **All channels** to clear the filter.

The **Simulation** monitor shows output from built-in examples. These require a configured vision model, even when the GPU is free. Scene previews and scripted demonstrations use the installed simulator without a vision model. Find their results under **Run history → Scene recordings**. A completed demonstration can supply episodes for scene policy training. Numerical datasets use eligible simulation runs listed under **Datasets**.

To stop the current built-in simulation, select it in **Run monitor** and choose **Cancel**. Workspace editors can also cancel from the run detail page. **Cancelling…** stays disabled until the state changes. The guard gives the native process up to ten seconds to stop, then stops remaining helpers. Under normal conditions allow 15 seconds for release. For Isaac and workcell runs, a separate guard keeps the GPU and preview reserved until Docker confirms removal of the run’s container, even if the launcher stops unexpectedly. Cleanup can take longer if Docker is unavailable. **Cancelled** keeps the logs and partial files for inspection without a score. A time limit instead produces **Failed** with the limit in seconds.

### Comparing yellow cube grasp records

The defaults below come from the [grasp profile](../configs/simulation/grasp.json). For a historical result, use its saved settings and simulator revision. A complete one-second hold passes with a minimum lift of 50 mm, contact on both pads for at least 95% of the steps and no table contact. Compare results within each protocol because the controller inputs and scoring windows differ.

| Evidence | Built-in MuJoCo | Built-in Isaac | Scene editor |
| --- | --- | --- | --- |
| Selected point | Center of the yellow region containing the selected pixel. Green must exceed 65 and the area must be 16–2,500 pixels. | Center of the selected yellow region, 16–2,000 pixels. No minimum green value. | The visual target method projects the selected pixel through the calibrated camera onto the specified cube’s top face. |
| Native measurements | 500 Hz. Active pad and table contacts come from the physics solver. | 240 Hz. Each contact force must exceed 0.001 N. | Uses the selected engine’s rate and the last full second of measurements. An incomplete window has no verdict. |
| Finished record | `result.json` includes `engine`, `seed`, `simulator_revision` and a flat `status`. | `result.json` includes `engine`, `simulator_revision` and `status`. A measured hold includes `native_control_steps`. | `report.json` separates `engine` and `engine_version`. Method and control reports record `target_id` and `metrics.task_success`. |
| Unsuccessful selection | A miss with a visible target records `grasp_failed` and `target_missed`. A blank frame is a run error. | A single selection uses the same rule. A multi-turn policy may retry. Exhausting the budget without a hold gives `budget_censored` and `valid_for_success_rate=false`. | The visual target method records its decision and `selected_center_m`. The measured hold determines the verdict. |
| Progress and replay | `mujoco-event.json` with JPEG, `trajectory.jsonl`, `hold.jsonl` and `replay.mp4` when available | `isaac-grasp-event.json` with JPEG, the same trajectory and hold files, and `replay.mp4` when available | `progress.json`, `frame.jpg`, `trace.jsonl` and `replay.mp4` when available |

## Model arena

Open **Evaluation → Model arena**. Every arena page shares one header with four views: **Overview**, **Leaderboards**, **Compare** and **Sources**. A model page keeps the header and adds a breadcrumb back to the overview. **Refresh results** reads the registered sources again. **Run in the lab** opens the lab tab of the most recently measured suite, where you choose a checkpoint and select **Run benchmark**. **Compare** holds up to four published models. **Compare lab checkpoints** opens **Compare checkpoints** for your own results. [Open the arena](/workbench/#arena)

Rankings open with models tracked by the lab, including registered foundation models, OpenVLA, workspace adapters with matching model IDs, matched models imported into this workspace, visible checkpoint families and their published variants. **Full model list** saves a separate choice for each account and workspace, including leaderboard detail. Official ranks keep the publisher’s original denominator. The research gateway indexes native evaluations every 30 seconds and checks registered publishers and URL-based workspace imports daily, including while all browser tabs are closed.

Open a RoboDojo leaderboard to see the publisher’s dimensions and individual tasks beside the aggregate score and success rate. Use **Task results for model** to switch entries. Other curated benchmarks show the suites published in their source table. Workspace evaluations show the task metrics and observed counts from the run report. Imported tables retain additional columns under their source names.

The overview is a matrix with base models in rows, grouped by publisher, and benchmarks in columns. Column bands separate **Official leaderboards** (publisher ranks), **From papers** (arena ranks), **Lab · ours** and **Imported** boards. A row shows its variants' results inside its cells: π0.5's RoboDojo cell is the π0.5 RoboDojo entry, marked with a dot and named on hover. Turn on **Variants as rows** to give each variant its own row. **Has a result** hides rows with no score in the shown columns. **Publisher** and **Fits** narrow the rows. Hover a cell for its value, rank, protocol and source. Click it for the leaderboard or the lab run. Tick two to four models for the **Compare** tray. A dash means no reported result for that model and protocol.

**Color** shades each cell within its column by default. Choose **0–100** for the absolute scale where the unit has one. The footer lists RoboDojo entries that are not yet arena models, with suggested matches such as RDT → RDT-1B, when **Full model list** is selected. **Hide entrant rows** collapses them and **Show as rows** shows them again.

### Choose the benchmarks you see

Open **Columns**. The default view shows **RoboDojo Sim**, **RoboDojo Real**, **LIBERO** and **RoboCasa**. Check a benchmark to add it. Switch a benchmark's suites on to add individual suites such as LIBERO Long. Drag the chips under **Shown**, or focus one and press the left or right arrow, to reorder within a band. **Save columns** stores your view for your account in this workspace. **Reset to lab default** returns to the workspace default. Workspace editors can choose **Lab default** to set the columns every member without a view of their own starts from. Add a workspace lab suite to show your own checkpoints, in their recorded units, beside the public benchmarks.

### Read a ranking

**Publisher #28/60** means the publisher ranked the entry 28th among 60 entries on the official board. **Workspace** ranks use the imported table. **Lab** ranks use the latest comparable run per checkpoint under the same protocol and metric.

**Arena** ranks count scores before search and filters. **Overview** groups variants by default. **Leaderboards** counts individual checkpoints. Both include other protocols marked **≠** unless you select **Same protocol only**. **Compare** ranks verified reference results across the current model list and identifies the leader among the selected checkpoints for each suite. When a grouped score comes from a variant, its card links to that checkpoint. [How Compare selects results](arena-ingestion.en.md#compare-published-results)

Hatched cells were run by a third party. A dashed outline marks our lab. An ochre corner marks a value not yet confirmed. Read the unit below each column. RoboDojo's official policy rank uses its composite score in points. Binary task success is a separate percentage. The simulation and hardware tracks have separate entrants and denominators. In the 18 November 2026 edition, the publisher lists Pi-05 at **28/60** in simulation (11.44 points, 6.93% success) and **5/14** on hardware (22.90 points, 12.80% success). [RoboDojo Sim](https://robodojo-benchmark.com/leaderboard?bench=sim) · [RoboDojo Real](https://robodojo-benchmark.com/leaderboard?bench=real)

Model profiles preserve checkpoint and training differences. For example, the Hugging Face LeRobot LIBERO result of **97.50%** used another 6,000 training steps starting from the π0.5 LIBERO checkpoint. OpenPI reports **96.85%** for its checkpoint. The community Space is another source with its own list of models. [LeRobot evaluation](https://huggingface.co/docs/lerobot/en/libero#reproducing-published-results) · [OpenPI results](https://github.com/Physical-Intelligence/openpi/blob/2d70d966582e711128ad8358d8dbf23d2cc3d658/examples/libero/README.md#results) · [Hugging Face LIBERO leaderboard](https://huggingface.co/spaces/HuggingFaceVLA/libero-vla-leaderboard)

The optional **RoboDojo Agent (Sim)** column follows the publisher’s separate agent competition. Its ranks use the eligible agent submissions and the agent protocol. Open the source to inspect submissions the publisher lists as unranked. [RoboDojo agent leaderboard](https://robodojo-benchmark.com/leaderboard?bench=sim#agent)

### Import a leaderboard or a paper

Open **Sources → Import a leaderboard or paper**, or **Import** on the overview. The import runs in four steps.

1. **Source.** Paste a public HTTPS link: an arXiv paper, a paper PDF, a leaderboard web page with a table, a Hugging Face leaderboard dataset or Space, or a CSV or JSON export. **Recognized as** shows how the link will be read. For a file, select **Upload CSV, JSON or PDF** and give its publisher URL. Click **Read source**.
2. **Read.** The Simulation Computer downloads the source and lists what it found. For an arXiv link it reads the paper's HTML version, where tables keep their captions, merged headers and section rows. An arXiv PDF link or another PDF is read with PyMuPDF and shows the rendered region of the chosen table. Pick the table that holds the results. **Checked** names score cells that are not numbers.
3. **Match.** Check the model and score columns. Enter the board name, protocol, metric, unit and ranking direction. Map each row to an arena model only when its identity is certain. Exact names are suggested and can be changed. Unmapped rows keep the publisher's name. For example, the OpenVLA-OFT paper's Table I gives π0 at 94.2% and OpenVLA at 76.5% LIBERO average.
4. **Add.** **Add leaderboard** stores the rows and the original bytes in the active workspace. Nothing is added before this step. Add the board in **Columns** to show it in the overview. On the board's page, **Download source snapshot** returns the stored bytes, **Refresh leaderboard** reads an online source again and keeps the last usable result after a failure, and **Remove leaderboard** deletes it after confirmation. Viewers can read boards and choose columns. Editors can import, refresh and remove. [Open imports](/workbench/?view=imports#arena)

### Inspect a published result

Open a score's citation for the publisher, model row, paper table or model-card section, pinned revision and document SHA-256. Successes and observed episodes appear where supported by the source. For example, Xiaomi reports **74.5%** in its RoboCasa paper and **1,781 successes in 2,400 episodes (74.21%)** for the released evaluation checkpoint. Quoted baselines can have different trial counts from the authors' own experiments. [Paper table 2](https://arxiv.org/html/2607.15330v2#S3.T2) · [Released checkpoint reference result](https://huggingface.co/XiaomiRobotics/Xiaomi-Robotics-1-RoboCasa/blob/82b7c2210c1a39fca4a87e681cffbbed134ccde0/README.md#robocasa-evaluation)

### Check model and GPU requirements

Open the model profile for parameter count, inputs, supported arms, license and linked weights where published. Checkpoint inventory gives its revision, file count, size in decimal GB, and the tensor parameter count when available. The Foundation training section lists the actual pinned code and training assets, supported modes, minimum GPU count and configured memory requirements in GiB. Use the hardware-fit estimates for screening, then inspect the selected recipe and GPU inventory before submission. A reference bound, an estimate and a measured training run answer different questions. [Foundation training guide](foundation-training.en.md)

### Run a lab benchmark

1. Select the active workspace and a lab suite. The list uses eligible checkpoints that the signed-in account can access. As an editor, choose **Run benchmark**, select the checkpoint and GPU, check the evaluation settings and submit. Follow the run for progress, errors and the saved report.
2. **LIBERO · held-out action prediction** evaluates OpenVLA's base and adapted predictions against the same pinned demonstration frames. **π0.5 · LIBERO held-out continuous actions** requires a compatible π0.5 LIBERO checkpoint. Its configured protocol evaluates a separate episode at frames 0, 141 and 283 with fixed noise and denoising settings. Translation RMSE uses native controller units, with lower values indicating closer action predictions. These offline scores measure action prediction. Robot task success needs rollout episodes with an evaluator verdict. [OpenVLA protocol](../configs/evaluation/libero-heldout-actions.json) · [π0.5 protocol](../configs/evaluation/pi05-libero-heldout-actions.json)
3. Open **Run** or **Report** to inspect the checkpoint, metric and observed sample or episode count. The lab board ranks the latest comparable run per checkpoint within an identical protocol and metric. Earlier attempts remain available, including failures, cancellations and rows with insufficient evidence. Public benchmark scores and workspace evaluation results have separate boards.

### Refresh and review sources

A signed-in viewer can read public measurements and permitted lab results. An editor can start a pull with **Refresh results** or **Sources → Pull all now**, follow per-source progress or stop it. After a pull, **Pull N with problems** reads only the changed and unreachable sources again, and the retry button on a row reads that one source. The other sources keep their last readings. Sources with table readers re-extract the scores. Other sources update metadata such as model revision or parameter count. A source error preserves its last usable measurements. Packaged publisher snapshots with reproducible evidence can appear in the reference ranking immediately. **Review** records a separate administrator decision to confirm a snapshot, accept a detected change or keep the previous value. **Change log** records the reviewer and decision time.

A changed document revision, document digest or trial count can change which experiments are comparable. Accepting the new score saves its evidence and places it in the contextual results until the reference protocol is registered for that document. A failed or incomplete table leaves the previous scores available and the pull continues with other sources. Newly accepted parameter counts link to their pinned model metadata. A successful pull that finds the field has been withdrawn clears its pending proposal.

Families, logos, source identity, reported values and benchmark protocols live in `configs/model_arena/registry.json`. Table selectors and transport settings live in `configs/model_arena/extractors.json`. Defaults allow 12 seconds per request and up to 4,000,000 bytes per source document. After a successful table pull, the Simulation Computer preserves the document bytes under `var/dozo/arena/snapshots/<sha256>` and stores the current measurements, pending changes and review history in `var/dozo/arena/state.json`. Closing a browser leaves these records intact.

## Research assistant

Under **Platform → Research assistant**, compare arena results, inspect runs or draft a workspace file. Choose a model in the composer, then its **Effort** and, if needed, **Context window**. Each choice is saved at once. The available effort levels depend on the model. **Expand** opens a result in a side panel at a larger size. Press **⌘J** or **Ctrl+J** to open the floating window on another page. [Using the research assistant](research-assistant.en.md) · [Open assistant](/workbench/#assistant)

## Manage experiments

Open **Run history → Scene recordings** to find scene recordings across scenes. Return to **Run history** to resume your filters and the selected archive analysis tab. Search by scene name, run ID or state, and filter by simulator or experiment. **Open replay** returns to the exact saved scene version and recording. A run whose stored record is damaged stays in the list as **Unreadable**. Restore its `job.json` from a backup to open it again. The **Checkpoints** page shows stored model files, their sizes, training metrics and evaluations linked to each model. Tags, favorites and filters help find a model again. Moving weights to Trash keeps its run history. Permanent deletion is available from Trash for eligible weights and requires a separate confirmation. **Settings** in the account menu opens a dialog over the current workspace. Local display preferences and shared research defaults take effect on manual save. [Scene file and online library guide](scene-studio.en.md) · [Research defaults](research-config.en.md)


In **Spatial**, the point count reports the depth stream. The neighboring arm status identifies a URDF or STL file that is still loading. The browser retries interrupted downloads and displays the arms when all meshes are ready. The Simulation Computer serves the model meshes and relays live camera and telemetry requests to the Onboard Computer.

The workcell records camera health all the time. It produces the RGB preview, depth preview, raw depth and point cloud only when a view, a calibration or a snapshot asks for them, and stops each about 8 seconds after the last request. Reopening a layer wakes it. Diagnostic captures of a fixed length keep the complete evidence. A Jetson release rebuilds the capture program when its source changes, with a C++17 compiler and the pkg-config files of realsense2 and opencv4.

### Register lab hardware

As a platform administrator, add the model to **Hardware → Library** once. Then open **Hardware → Devices**, choose **Register device** and assign an individual specimen its own stable ID, model, experiment role, interface and optional serial or asset tag. Select **Register** to save it. A device can be registered offline. Each row has **Edit** and **Remove**; removal asks once for confirmation. An existing model can be removed after its devices have been removed or reassigned, and the page then returns to the library.

Choose a known monitor stream to display the device's live status. USB devices that the workcell's latest scan reports appear in the observation source list. A USB scan reads Linux descriptors on the Onboard Computer; the displayed timestamp records when a device was seen. Its binding includes the physical port, so update the link after moving the cable. An unlinked device shows **Registration only**. A custom model records inventory metadata; sensor acquisition, motion and scene geometry each require a compatible driver or asset.

The Simulation Computer stores records, revision checks and audit events in the account database. Hardware registration changes inventory metadata only.

## Loading and synchronizing a page

The page frame and table headers appear first. Individual sections fill as their data arrives. Returning to a recently opened catalog reuses the current workspace snapshot until its next check. Reload the browser to request the current page immediately. A temporary service outage keeps the last readable results and the open form. Confirmed permission changes and session expiry clear private data. Idle lists synchronize at their configured intervals. Active runs and device telemetry use their faster update rates.

### Keep your edits

Selecting text and releasing the pointer outside a dialog leaves the dialog open. To dismiss it, use **Cancel**, press **Escape**, or click the backdrop. If the gateway times out during a save, check the record before trying again. The server may have accepted the change. For a simulation launch, check **Run history** before starting another run.

If someone else saves the same study, device or hardware library entry first, the editor keeps your draft and reads the current revision. Expand the current record to compare it with your entries. Review the values you want to keep and save again. A new registration still needs an unused ID.

In **World transfer**, recordings selected for training stay selected when you switch steps in the same experiment. **Scene editor** keeps run settings when you save a scene revision. In **Foundation models**, leave a numeric field to check the new parameters. Wait for the current readiness result before starting the run.

### Read a long leaderboard

In **Model arena → Leaderboards**, **Full model list** initially shows 50 rows on long published boards. Select **Show all** to see the remaining rows. Search, filters and sorting apply to the entire board. The **Overview** header shows counts, source freshness and a link to items needing attention. Hover over a score or focus it with the keyboard to see its evidence and rank.

### Inspect measurements and launch work

Use **Simulation → Show trends** to expand the Simulation Computer readings. **Show data table** opens the plotted values for keyboard inspection. Close the table with Escape. In **Run history**, switch between **Runs**, **Analysis** and **Trash**. Search waits for a quarter second after typing stops and keeps the previous rows visible during the next read.

**Datasets** and **Manage runs** put secondary actions under **More**. Choose **Training → New training run** to open the launch form. Check the reason beside a disabled action before starting a run. If a record is unreadable, the list shows the error and withholds actions for that record. In **Checkpoints**, select at least two records to compare. A dash means a stored size was not reported. The column disappears if no size is available.

### Save changes across Settings

Read the scope at the start of a section. **Save all changes** saves edited sections in sequence. To save just one group's overrides, use the save button in **Workspace defaults** or the node policy section. If a later section fails, the dialog lists the sections already saved. Review the remaining draft before trying again. A revision conflict requires checking the latest saved values before submitting another change.
