# OpenDive on Windows

## Start on Windows 10 / 11

1. Download this repository (green **Code** button → **Download ZIP**) and unzip it to a folder you will keep, for
   example `Documents\OpenDive`.
2. Double-click **`Install OpenDive.cmd`**. It needs no administrator rights, installs Python if you don't have it,
   and adds OpenDive to the Start menu and the desktop. If Windows says it protected your PC, choose
   *More info → Run anyway*.
3. The setup opens: choose your AI (OpenAI, Gemini, Claude, Grok, Mistral, ...), paste its API key, allow screen and mouse, done.
4. The OpenDive window opens. Click **Start talking**, or type what you want done.

| | |
|---|---|
| **Ctrl+Shift+Space** | start / pause listening |
| **Ctrl+Alt+Space** | type instead of talking (or click the pill) |
| **Esc Esc** | stop at once |

Then say "open Spotify", "reply to this email and say Thursday works", or "what does this error mean?".
While it works, your mouse pointer is hidden and OpenDive's own cursor shows what it does; afterwards your pointer is back
where you left it. Move the mouse to take over at any moment.

**To quit**, close the window, or right-click the orb or the icon next to the clock and choose *Quit OpenDive*. Settings
are in the window. To update, download the new version and run its
installer; it stops and replaces the old one, whatever folder that is in. To remove it, run `install.ps1 -Uninstall`.

Voice and actions are billed to **your** account with the AI company you chose; the pill shows the running cost. OpenDive acts right away
and **does not ask again before sending, paying or deleting**. Windows does not let it click in programs that run as
administrator or in permission prompts.

**More than clicking.** In OpenDive's window: *Apps* connects Notion, Todoist, Linear, GitHub or, through Zapier, Gmail, Google
Calendar and Slack, so OpenDive works in them directly (there it asks before it changes something). *Routines* are several steps
under one name: "when I say start work, open Outlook and Slack". *Watch me* learns a task you do once; say "do" and its name to
repeat it. "Remind me in 20 minutes to ..." works too. *Privacy* lists
the apps OpenDive must never see. OpenDive also reads documents and web pages, looks things up, writes files and, after you
click Yes, runs a PowerShell command.

**Instant.** Your PC does everyday things by itself, without the AI model: "set a timer for 10 minutes", "remind me to call mom at 5",
"put Chrome on the left and Spotify on the right", "close Spotify", "turn on dark mode", "brightness 40%", "take a screenshot",
"open Bluetooth settings". *What to say* in the window has more. A timer rings while OpenDive is running.

**Cheaper.** *Cost* in the window has three modes. "Balanced" is the default. "Lowest cost" listens to one request per press
instead of holding a conversation. You can set a daily limit there. More: [`opendive/platforms/windows/README.md`](../opendive/platforms/windows/README.md).
