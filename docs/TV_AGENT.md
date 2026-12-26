# JARVIS TV agent (vision-driven TV control)

JARVIS watches the television through a camera, asks the paid Gemini brain what
is on screen and which remote key to press next, and sends that key over the
owner-paired VIDAA link. It closes the loop a human does: **look, press, look,
press** — so it works with the TV's own apps (Crunchyroll, Netflix, JioHotstar,
Prime Video, …) and is immune to the HDMI/DRM screen-capture wall, because the
camera sees the panel, not a protected frame buffer.

- **Eyes:** `jarvis.vision.camera.OpenCVCameraSource` on the TV-facing camera
  (raw frames — no overlay/watermark).
- **Brain:** `jarvis.operator.brain.GeminiOperatorBrain` (paid lane,
  `JARVIS_GEMINI_PAID_API_KEY`, spend-limited).
- **Hands:** the proven VIDAA client (`jarvis.vidaa.manual`), allowlisted keys
  only.
- **Loop:** `jarvis.tv.agent.TvAgent` — observe → decide → act → confirm → repeat.
- **Voice:** `control_tv` tool, wired into the active-speaker runtime, **on by
  default**.

## Safety (enforced in code, not just the prompt)

- **Never** acts on a sign-in, payment or PIN screen — it stops and hands back to
  the owner (`models.SENSITIVE_SCREENS`).
- Asks for confirmation before any action the brain flags as spending money.
- Only the allowlisted VIDAA remote keys can be sent; only a private-LAN
  (RFC1918) TV target is accepted; apps launch only by an exact name the TV
  reports.
- Never types credentials. Search is done by driving the on-screen keyboard with
  arrow keys — no password/keyboard API is used.
- Stops instead of guessing when the screen stops changing, and at a step limit.

## Configuration

Set on the Windows PC (environment or `machine.json`):

| Key | Meaning | Default |
|---|---|---|
| `JARVIS_TV_CONTROL_ENABLED` | Master on/off | `1` (on) |
| `JARVIS_TV_HOST` | Owner-verified TV IP (private LAN) | — (required) |
| `JARVIS_TV_MAC` | Owner-verified TV MAC | — (required) |
| `JARVIS_TV_PROTOCOL_VERSION` | VIDAA protocol | `3290` |
| `JARVIS_TV_CAMERA_DEVICE_INDEX` | TV-facing camera index | Lenovo index |
| `JARVIS_TV_MAX_STEPS` | Max loop steps per request | `25` |
| `JARVIS_TV_CALIBRATION` | Path to perspective-calibration JSON | none (optional) |
| `JARVIS_GEMINI_PAID_API_KEY` | Paid Gemini key (shared with operator) | — (required) |

The TV, pyvidaa, OpenCV and google-genai are already present on the owner PC
(used by the existing VIDAA CLI, vision and operator). A static DHCP lease for
the TV avoids the IP-changed problem seen during pairing.

## Live test (owner / Codex, on the PC)

```powershell
$env:JARVIS_TV_HOST = "192.168.1.6"
$env:JARVIS_TV_MAC  = "<owner-verified-TV-MAC>"
# JARVIS_GEMINI_PAID_API_KEY already set for the operator

.\.venv\Scripts\python.exe -m jarvis.tv "open Crunchyroll and play Dragon Ball Z"
.\.venv\Scripts\python.exe -m jarvis.tv "turn the TV volume down"
```

It prints a JSON transcript of every step (screen, highlighted item, key sent,
outcome) and the final status: `completed`, `halted_sensitive`,
`needs_confirmation`, `stuck`, `max_steps` or `error`. By voice, just say e.g.
"JARVIS, play Dragon Ball Z on Crunchyroll" — the `control_tv` tool runs the same
loop.

## Optional: camera-angle calibration

The camera sits to one side, so the screen is a trapezoid. The loop works on the
raw frame (menu text is readable at the tested angle), but if far-side text ever
reads small, create a one-time calibration file and point
`JARVIS_TV_CALIBRATION` at it. Corners are the four TV-screen corners in camera
pixels, ordered **top-left, top-right, bottom-right, bottom-left**:

```json
{ "corners": [[x_tl,y_tl],[x_tr,y_tr],[x_br,y_br],[x_bl,y_bl]],
  "width": 1280, "height": 720 }
```

Each frame is then warped back to a clean rectangle before it reaches the brain.

## What live validation still needs to confirm (PC side)

- Menu-reading accuracy at the fixed camera angle across apps, and reliable
  detection of the highlighted tile (the loop self-corrects per step, but
  measure how often it mispresses).
- End-to-end runs for a few goals (open app, Continue Watching, search-and-play).
- Per-task Gemini cost against `JARVIS_OPERATOR_DAILY_LIMIT_INR` (the TV agent
  shares the operator's daily spend ledger).
