# Windows acceptance: owner approval, release slots, isolated builder

One procedure for the owner's PC, in order. Each part ends with what to check
and how to undo it. Nothing here is automatic: every merge, the move of
production to release slots and the builder's activation are the owner's
steps. Stop at any failed check and send the output.

Paths assume the install at `E:\Jarvis\App` and its `.venv`.

```powershell
$App = "E:\Jarvis\App"; $Py = "$App\.venv\Scripts\python.exe"; $env:PYTHONPATH = "$App\src"
```

## 0. GitHub settings (owner only; the assistant cannot change rules)

1. Merge the trusted approval check first (it judges other PRs only once it is
   on main): PR #381 "CI: trusted owner approval bound to the reviewed commit".
   It is approved the old way, once: add the label
   `owner-approved-protected-change` to #381.
2. Settings → Rules → "Main safety gate" → required status checks: add
   `owner-approval / protected-core`, `windows-full-pytest`, `promotion-policy`
   (keep `ruff`, `pytest`). Remove `protected-paths` once the new check shows up.
3. Approve a protected-core PR by commenting exactly
   `/approve-protected <full 40-character SHA of its current head>`.
   A new push needs a new approval. Write it yourself on GitHub. The
   assistant's working session signs in with your GitHub account, so it could
   technically post such a comment or add the label; it never does. Treat any
   approval you did not write as a red flag and tell the assistant.
4. Builder identity: create a separate GitHub account (not yours), invite it to
   the repository with Write access, and create a fine-grained token for it:
   this repository only; Contents and Pull requests read/write; nothing else.
   Main's ruleset (PR required, no bypass for it) keeps it off main.

Undo: revert the workflow PR; restore the previous required checks.

## 1. Merge order

`#379` (operator answers, scoreboard integrity) → operator reliability
(`#385`) → privacy cleanup → builder (`#382`) → release slots. Each needs its checks green and, where it touches the
protected core, your `/approve-protected <sha>` comment. After each merge:

```powershell
cd $App; git pull
```

(The last `git pull`: from then on, production updates are deploys, part 2.)

## 2. Production on release slots (after the release-slot PR is merged)

The supervisor keeps running from `E:\Jarvis\App`; JARVIS itself runs from an
exact release folder (`%LOCALAPPDATA%\JARVIS\releases\<sha>`); the records are in
`%LOCALAPPDATA%\JARVIS\deployment` (`active.json`, `lkg.json`, `recovery.json`,
`owner_releases.db`).

### 2a. Adopt the running version (no switch yet)

```powershell
& $Py -m jarvis.promotion.owner_release deploy --repo $App
& $Py -m jarvis.promotion.owner_release status --repo $App
```

Expected: the first `deploy` builds the current commit's own Python
environment (in `%LOCALAPPDATA%\JARVIS\deployment\envs`; the first build
downloads JARVIS's packages and takes a while, several GB on disk), adopts the
commit as the first Last Known Good and reports "already running"; `status` shows Active = Last Known Good =
that commit. Restart JARVIS (`Start-Jarvis.ps1`): the console says
"Starting durable active release <sha>". Talk to JARVIS normally for a minute.

### 2b. A real update

After the next merge on GitHub (any small PR):

```powershell
& $Py -m jarvis.promotion.owner_release deploy --repo $App
```

Expected: "Staged <new> (Last Known Good <old>)" and whether automatic rollback
is possible (not possible across a database migration, a configuration change,
or if the old version's environment is missing or broken; then you are told
instead). The new version gets its own environment from its own dependency
list (reused when the dependencies did not change); nothing you install by
hand affects a release. If the build fails, the deploy is refused - send the
message. At most three environments are kept (running, Last Known Good,
candidate).
Restart JARVIS: "Starting owner release <new>"; `status` shows
`new_runtime_verified; watch: observing`. In Task Manager the JARVIS runtime's
`python.exe` runs from `...\deployment\envs\<id>\Scripts`, not `E:\Jarvis\App\.venv`.

### 2c. Rollback drill (controlled)

While the new release is being watched, end the JARVIS runtime process three
times within 30 minutes (Task Manager → the `python.exe` running
`jarvis.voice.production_runtime` → End task; Self-Repair restarts it after
the first two - if it stops restarting earlier, that is a finding to report).
Expected after the third: "I went back to the previous version
<old>" at your next conversation, `status` shows Active = the Last Known Good,
the switch record is cleared. To run the new version again: `deploy` it again.

### 2c-2. Missing environment drill

After `deploy` of a new version (2b) and before restarting JARVIS: close
JARVIS, then in `%LOCALAPPDATA%\JARVIS\deployment\envs` rename the NEW
version's folder (the newest one; `status` names it) by adding `.off`. Start
JARVIS. Expected: it does not start the new version on any other Python; the
console says "Release not started: ... environment is missing or broken", it
goes straight back to the previous version (no three tries) and tells you so.
Rename the folder back and `deploy` again to retry the new version.

### 2d. The watch

Use JARVIS normally. After 3 days with at least 4 hours of use and 20 spoken
turns, the release becomes the Last Known Good by itself (`status`). Too little
use extends the window (up to 14 days, then you are asked); clearly worse
(failures, latency, task failures, stalls) → one notice, no automatic rollback.

Undo part 2 entirely: `$env:JARVIS_OWNER_RELEASES="off"` before starting JARVIS
stops the watch; deleting `active.json` and `recovery.json` in
`%LOCALAPPDATA%\JARVIS\deployment` returns production to running from
`E:\Jarvis\App`.

## 2e. Operator reliability (after #385; use a fictional test contact)

1. "Send <test contact> 'test'": JARVIS asks before sending; the question
   names the window it reads (`It happens in the window "..."`) and asks you to
   check it is the right chat or recipient - answer "no" if the window is
   wrong. After "yes" it reports done only once the message shows as sent (not
   while it sits in the box), as `I sent "test" in "<window>"`.
2. Start a longer task and say "stop": JARVIS stops without a word; the
   console log shows `Operator finished | state=stopped`.
3. Start a task, then correct it ("no, the other chat"): it re-plans and does
   not finish the old plan.
4. Ask it to click a chat app's send arrow: it always asks for your yes.
5. Replace the contents of `operator_spend.json` with garbage: the operator
   refuses paid calls for the rest of the day, also in a new task (the lock is
   saved); an `operator_spend.json.unreadable-*` copy is kept. Restore the
   file (or delete it) afterwards.
6. Make `operator_spend.json` read-only (Properties → Read-only) and give the
   operator a task: it refuses to make the paid call because the spending
   cannot be recorded. Clear Read-only afterwards.
7. (Not provoked by hand; by design.) If a send you approved ends with an
   unknown outcome, JARVIS never sends it again; it says it is not sure
   whether it went through in that window and asks you to check.

## 3. The isolated builder (only after parts 0-1; activation is separate)

1. Install Docker Desktop (WSL2 engine) and start it. Install Claude Code:
   `npm install -g @anthropic-ai/claude-code`.
2. ```powershell
   powershell -ExecutionPolicy Bypass -File $App\tools\windows\Register-JarvisImprovementBuilder.ps1
   powershell -ExecutionPolicy Bypass -File $App\tools\windows\Register-JarvisImprovementBuilder.ps1 -SaveToken
   ```
   `-SaveToken` asks for the agent's Claude token (`claude setup-token`) and the
   builder account's GitHub token (part 0.4), stored encrypted for your Windows user.
3. ```powershell
   powershell -ExecutionPolicy Bypass -File $App\tools\windows\Register-JarvisImprovementBuilder.ps1 -Acceptance
   ```
   Builds the sandbox image, then: isolation probes (user, capabilities,
   mounts, network per mode), the privacy canary, the publishing identity
   (must not be you), and one real run - real Claude Code in the sandbox, a
   clean dependency install with vulnerability rescan, sandboxed tests and
   main's own tests, then a draft PR `[builder acceptance - will be closed]`
   opened by the builder account, verified and closed. Expected: "Builder
   acceptance PASSED", `%LOCALAPPDATA%\JARVIS\builder\acceptance.json` with
   `"passed": true`, a closed acceptance PR on GitHub authored by the builder
   account, no leftover containers (`docker ps -a`).
4. Activation is a separate decision, made only after you have sent the
   results of parts 2 and 3 and approved them:
   `Register-JarvisImprovementBuilder.ps1 -Activate` (type ACTIVATE). Any later
   change to the builder, sandbox or scanner pauses it until step 3 is re-run.

Undo: `Unregister-ScheduledTask -TaskName "JARVIS Improvement Builder"` and
delete `%LOCALAPPDATA%\JARVIS\builder\activated`; revoke the builder token on
GitHub.
