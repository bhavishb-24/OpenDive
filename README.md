# opendive

**talk to your computer and it does the thing.** opendive hears you live, sees your screen, and clicks, types and opens stuff for you. free, open source, for mac and linux.

[![tests](https://github.com/bhavishb-24/OpenDive/actions/workflows/tests.yml/badge.svg)](https://github.com/bhavishb-24/OpenDive/actions/workflows/tests.yml)

![opendive clicking a link and reading a number off the screen by voice](assets/demo.gif)

*a real run: real speech, real gemini, real overlay. the page is a test page so nobody's desktop ends up on the internet.*

## what you can say

- "open notes and write down milk, eggs and bread"
- "search youtube for lofi"
- "where do i turn on dark mode?" (it points at it instead of clicking)
- "what does this error mean?"

simple stuff like opening apps, scrolling or changing the volume happens instantly, without asking the ai.

## install on a mac

you need macos 14 or newer and a gemini key, which you can get for free at [aistudio.google.com/apikey](https://aistudio.google.com/apikey).

```bash
git clone https://github.com/bhavishb-24/OpenDive.git
cd OpenDive
./install-mac.sh
```

then, in the window that opens:

1. pick your ai and paste your key. it checks itself
2. click **allow** for each permission and switch opendive on
3. try the shortcut, then your first request. a little orange flower at the top of your screen means it's running

to update, run `git pull` and `./install-mac.sh` again. to remove it, run `./install-mac.sh --uninstall`.

on ubuntu (x11 or wayland)? the steps are in [docs/linux.md](docs/linux.md). new in v0.4: a live plan in the pill, teach mode ("watch me"), a super+space command palette, a daily spend cap, wayland, and light/dark settings.

## how to use it

| do this | and it |
|---|---|
| press `ctrl + option + space` | starts listening. press again to stop |
| press `ctrl + option + t`, or click the pill | lets you type instead, mic stays off |
| press `esc` twice | stops whatever it's doing |
| right click the pill | opens the menu and settings |

## try it without giving it any access

this talks to gemini for real, but on a pretend screen with a pretend mouse. it's also how the gif was made. mac only, takes about 30 seconds.

```bash
python3.12 -m venv .venv && .venv/bin/pip install -e ".[all,test]"
GEMINI_API_KEY=your-key .venv/bin/python -m tests.live.gemini_live
```

```text
 11.0s  say     "Click the learn more link."
 13.4s  heard   Click the learn more link.
 15.0s  click   (318, 381)
 20.0s  say     "What is the big number on my screen right now?"
 25.4s  reply   That big number displayed on your screen is 4817.

  [ok] opened the app while the session was live
  [ok] clicked the link it was told to
  [ok] read a number that had just appeared
  [ok] clicked exactly once
  [ok] stayed connected the whole time
```

the normal tests need no key: `.venv/bin/python -m pytest -q`

## good to know

- **your voice streams live, your screen goes out about once a second.** that's the most gemini takes, so it won't follow fast video.
- **while it's listening, google gets your audio and your screen.** when it's not listening, nothing is sent unless you type a request. it stops by itself after 3 quiet minutes.
- **it really clicks.** it's told to only send, buy or delete things when you ask for exactly that, but it's an ai, so keep `esc esc` in mind.
- **free keys have limits.** if a model is busy it switches to another one. if they're all used up it tells you.
- **your key stays on your computer**, in `~/.config/opendive`.
- openai works too, pick it in settings. on the mac we've only tested gemini.

## something's off?

run `~/Library/Application\ Support/OpenDive/venv/bin/opendive doctor` and it tells you what's missing. the log is in `~/Library/Logs/OpenDive`. still stuck? [open an issue](https://github.com/bhavishb-24/OpenDive/issues).

## license

gpl-3.0. made by bhavish ballani and contributors. use it, change it, share it, just keep it open. want to help? see [contributing.md](CONTRIBUTING.md).
