# opendive

**talk to your computer and it does the thing.** opendive hears you live, sees your screen, and clicks, types and opens stuff for you. free, open source, for mac, windows and linux.

[![tests](https://github.com/bhavishb-24/OpenDive/actions/workflows/tests.yml/badge.svg)](https://github.com/bhavishb-24/OpenDive/actions/workflows/tests.yml)

<a href="https://github.com/bhavishb-24/OpenDive/releases/latest/download/OpenDive-mac.dmg"><picture><source media="(prefers-color-scheme: dark)" srcset="assets/download-mac-dark.svg"><img src="assets/download-mac.svg" alt="download for mac" width="272"></picture></a>

## what you can say

- "open notes and write down milk, eggs and bread"
- "search youtube for lofi"
- "where do i turn on dark mode?" (it points at it instead of clicking)
- "what does this error mean?"

simple stuff like opening apps, scrolling or changing the volume happens instantly, without asking the ai.

## install on a mac

1. [download it](https://github.com/bhavishb-24/OpenDive/releases/latest/download/OpenDive-mac.dmg), open the file and drag opendive into applications
2. open it. the first time, macos says it can't check who made it, because we don't pay for an apple developer account. go to **system settings > privacy & security**, scroll down and click **open anyway**
3. follow the setup. it takes about 3 minutes and you need a gemini key, which is free at [aistudio.google.com/apikey](https://aistudio.google.com/apikey)

it tells you when there's a new version and updates itself with one click. still on 0.4.1? that one can't yet, so download it again once and allow the permissions again. to remove it, drag it to the trash.

<details>
<summary>intel mac, or rather build it yourself?</summary>

```bash
git clone https://github.com/bhavishb-24/OpenDive.git
cd OpenDive
./install-mac.sh
```

to update, run `git pull` and `./install-mac.sh` again. you keep your permissions this way. to remove it, run `./install-mac.sh --uninstall`. we haven't tried it on an intel mac yet.

</details>

## install on windows 10 or 11

1. click the green **code** button above, then **download zip**, and unzip it into a folder you'll keep
2. double click **install opendive.cmd**. if windows says it protected your pc, click **more info > run anyway**
3. paste your openai key and click **start talking**

the shortcuts there are `ctrl + shift + space` to talk and `ctrl + alt + space` to type. more in [docs/windows.md](docs/windows.md).

## install on linux

on ubuntu (x11 or wayland)? the steps are in [docs/linux.md](docs/linux.md).

## how to use it

| do this | and it |
|---|---|
| press `ctrl + option + space` | starts listening. press again to stop |
| press `ctrl + option + t`, or click the pill | lets you type instead, mic stays off |
| press `ctrl + option + p` | opens a search box with your recent requests and saved skills |
| say "watch me", do something, say "done, call it morning routine" | learns it. say "do morning routine" to run it again |
| press `esc` twice | stops whatever it's doing |
| right click the pill | opens the menu and settings |

## try it without giving it any access

this talks to gemini for real, but on a pretend screen with a pretend mouse. mac only, takes about 30 seconds.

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
- **while it's listening, google gets your audio and your screen.** when it's not listening, google gets nothing unless you type a request. once a day it asks github if there's a new version, you can turn that off in settings. it stops by itself after 3 quiet minutes.
- **it really clicks.** it's told to only send, buy or delete things when you ask for exactly that, but it's an ai, so keep `esc esc` in mind.
- **teach mode saves what you do** on your computer, including small pictures of your screen and what you type. it skips password fields. say "forget skill" and the name to delete one.
- **there's a daily limit** so it can't run up a bill. change it in settings.
- **free keys have limits.** if a model is busy it switches to another one. if they're all used up it tells you.
- **your key stays on your computer**, in `~/.config/opendive`.
- openai works too, pick it in settings. on the mac we've only tested gemini.

## something's off?

run `/Applications/OpenDive.app/Contents/MacOS/OpenDive doctor` in the terminal and it tells you what's missing. the log is in `~/Library/Logs/OpenDive`. still stuck? [open an issue](https://github.com/bhavishb-24/OpenDive/issues).

## license

gpl-3.0. made by bhavish ballani and contributors. use it, change it, share it, just keep it open. want to help? see [contributing.md](CONTRIBUTING.md).
