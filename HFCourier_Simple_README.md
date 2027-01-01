# HF Courier in plain words

*HF Courier used to be called HFLink (up to 1.9.17). Same program, new name. Your settings come over by themselves.*

*For version 2.0.10 (development). The full manual is README.md.*

## New in 2.0.10, in plain words

Fixes only. It works with 2.0.9 on the other stations.

* **No more slowing down on Linux.** The waterfall made the screen work harder every hour. It doesn't any more.
* **No more freezing when JS8Call hangs up.** HF Courier waits a little longer each time, and tells you what to change.
* **Waits for your other programs.** If fldigi or another program is transmitting through flrig, HF Courier waits. Click **Send now** if you don't want to wait.
* **Linux finds your radio again.** If the radio's cable or sound card gets a new number, HF Courier still finds it.
* **Low power** ignores an accidental second click.

## New in 2.0.9, in plain words

**Put 2.0.9 on every station.** It still works with 2.0.8, but both ends need 2.0.9 for the best of it.

* **Gets files through more interference.** When a piece arrives damaged, your station keeps it and adds the next copy to it, instead of starting over. Bursts of interference count for less.
* **Doesn't give up too soon.** "I heard you, but it was damaged" no longer counts as no answer.
* **Shows both directions.** While you're linked you see how you hear them **and** how they hear you.
* **Fast roll call.** Everyone on the air answers at once, in one of 14 spots. Two stations take about half a minute, however long your roster is.
* **On the network now.** A new choice in the list on the right: who is on, from the last roll call and from what you hear yourself.
* **Works with or without JS8Call.** Roll calls, Call Outs and Find go out on HF Courier's own signal first, then through JS8Call if it's running. Your station hears JS8Call whenever it's running, and answers either way.
* **One JS8 group for everyone: @HFC.** There are no group settings any more.
* **Interference doesn't hold up a transfer.** While you're linked, HF Courier waits only for other HF Courier signals.
* **Stations don't walk on each other.** If your station hears only one side of someone's transfer, it still waits until it's over.
* **Asks right away.** Press a button on a busy frequency and you get **Transmit anyway / Keep waiting** at once, not after a minute. The log says what it's waiting for.
* **No more made-up stations** like K43MEK6M97. That was noise that looked like a check-in.

## New in 2.0.8, in plain words

* **Updates button** on the main window. If there's a newer HF Courier, it asks "Install it now and restart?" Yes does the rest. It also checks by itself every 8 hours (you can turn that off) and says **Update available** when there is one. Nothing installs until you say Yes.
* **EMERGENCY** puts your station first in line to transmit. That's all it does now.
* **Friendly reminder** when you're outside your band privileges: **Send anyway / Cancel**. It stays quiet until you change frequency.
* **Same file, new name?** If the other station already has a file under another name, it isn't sent again. Your message still goes.
* **Roll call** ends early when nobody checks in.
* **Different versions:** the log says so when it meets a station running another version.
* **Remove roster** button: Settings > Network.
* **Linux:** double-click the scripts and choose Run or Run in Terminal; both work. Tooltips no longer flash in the corner of the screen.
* **Fixed:** when a station said "I already have that file", it could start talking before the other one had finished.

## New in 2.0.7, in plain words

* **Installs on older computers.** Some PCs from before about 2011 stopped with "Illegal instruction". The installer now picks versions of the math packages that work on them.
* **Desktop shortcut on Linux.** The installer asks at the end if you'd like one.
* **Fits small screens.** Nothing is cut off at 1024x768 and up: the file buttons move to a second line when they need to, and the Log always shows.

## New in 2.0.6, in plain words

* **Doesn't tie up your radio on a path that doesn't work.** If a station doesn't answer, HF Courier makes one round of 4 calls, then waits 5, 10, then 20 minutes (at most 3 rounds an hour). It tries again sooner when it hears that station.
* **Knows both directions.** Each answer now says how well the station hears you. If you hear a station but it doesn't hear you, the log calls it a **one-way path**, and no files go to it until it answers.
* **New limit: minimum SNR to start a file** (Settings > Limits, -3 dB). A file starts only when the path is that good **both ways**. Once started, it keeps going down to -5 dB; below that it pauses and picks up later where it stopped.
* **No more half-open links.** If the other station never heard your answer, HF Courier ends its side within about a minute instead of sitting "connected" for 15 minutes.
* **Files sent while you're linked** pick up where they stopped after the time limit, instead of being dropped.
* **A clearer log:** what it's waiting for, why a link ended, how far a file has got, and the cooldown.
* **One answer per JS8Call search**, and none to a station that keeps searching but can't hear you.

## New in 2.0.5, in plain words

* **LAN test works over Wi-Fi.** Wi-Fi loses some packets and sometimes delivers them twice or in bunches. That used to garble the sound, so calls retried for a long time and links stalled. HF Courier now fills lost bits with silence, ignores copies, and waits a moment before playing each transmission. With "send to IPs" blank, it now sends straight to the other HF Courier PCs it hears.
* **Put 2.0.5 on every PC** you test with.
* **The log explains delays:** it says when packets were lost, when the PC fell behind, and why an answer is waiting.
* **Faster Stations heard list** on slower PCs.

## New in 2.0.4, in plain words

* **White list is a checkbox** (Settings > Network), off by default. Importing a roster no longer turns it on by itself.
* **Network OFF check-in through JS8Call:** when someone sends HFC?, HF Courier asks you "Check in?" and checks in marked Network OFF if you say Yes.
* **Find through JS8Call waits for the answers,** counted from when JS8Call actually sends it. Before, it could give up before anyone had a chance to answer.
* **Fits smaller screens:** the log always shows, and the Settings tabs run down the left side.
* **Answers calls right away.** While two stations are connecting there's no waiting for the frequency to clear; before, a called station could wait until the caller had given up.
* **Newly heard stations go to the top** of Stations heard.

## New in 2.0.3, in plain words

* **Steady waterfall.** It no longer turns bright yellow and fades back to blue before and after a transmission. Transmissions show as a dark band.
* **Frequency marks** along the top of the waterfall: every 25, 100 and 500 Hz. The "Waterfall" heading is gone.
* **On-air test log.** Turn it on in Settings > Station when you test on the air. While it's on, a red TEST LOG tag shows. It records signal reports and timing only, never message contents, and goes into your problem report.
* **No tuner buttons.** ATU Tune and Tuner are gone: every radio switches its tuner differently, and with a resonant antenna you may not want it at all. Use your radio's own tuner buttons.

## New in 2.0.2, in plain words

* **JS8 groups.** Add your groups in Settings > JS8Call > JS8 groups, then pick one from the dropdown on the main window. HFC?, Call Out and Find go to that group. HF Courier never uses @ALLCALL.
* **Safer with flrig.** Auto ALC adjust and ATU Tune can't freeze flrig any more. If HF Courier can't read your radio's ALC, it tells you and sends nothing.
* **Tuner:** use your radio's own TUNER button.
* **The buttons moved:** Auto ALC adjust, ATU Tune and Tuner are now in the radio column, under the power.

## New in 2.0.1, in plain words

* **Radio column** next to the waterfall: TX or RX, your frequency (click a digit's top half to go up, bottom half to go down), mode, power and meters.
* **Auto ALC adjust** (next to TX drive): sets HF Courier's TX drive for you so the ALC stays at 0. It never changes anything in the radio.
* **ATU Tune** and **Tuner ON/OFF** for radios with a built-in tuner (removed in 2.0.2).
* **Shared files:** choose which files other stations can ask you for. Nothing is shared until you add it.
* **The Arbiter** (optional): if you run several programs on one radio, they take turns instead of talking over each other.

## What is HF Courier?

HF Courier is a program that lets ham radio stations send **messages, files and forms to each other over HF radio**, with no internet. It was made for your group's emergency communications.

Think of it like email over the radio:

* You type a message or attach a file and press **Send**.
* HF Courier finds the other station, connects, sends it, and checks that it arrived **exactly right**. Anything damaged is sent again automatically.
* If the other station is too far away, HF Courier can pass the message **through other HF Courier stations** (relay) to get it there.
* If nobody can reach that station right now, the message is **held, not lost**. It's delivered later, when the station is heard again.

It uses a narrow signal (500 Hz), so it's friendly to the band and other operators.

## What you need

* An HF radio with a data/USB-D mode and a sound card connection (built in, like the FT-991A's USB, or an interface like a SignaLink).
* **flrig**, to control the radio (frequency and PTT).
* A computer with Windows 10/11, macOS or Linux, and Python 3.11.
* Optional: **JS8Call** (for JS8 features), **FLMSG** (for forms).

## Install and start

1. Unzip the HF Courier folder somewhere, for example `C:\HFCourier`.
2. Double-click **Install (Windows).bat** (once). On Mac or Linux, use the matching installer in the folder.
3. Double-click the **HF Courier** icon on your desktop (or **Start HF Courier (Windows).bat**) to run it.
4. Put in your callsign and license class, pick your sound card and flrig, and you're set.

To update later: press **Updates** on the main window. No internet? **Settings > Install from a zip...** Your settings are kept.

## The main buttons

| Button | What it does |
|---|---|
| **Send / New Message** | Send a text, a file, or a form to a station. HF Courier connects by itself. |
| **Call Out** | Says "I'm here" to the net. Nobody needs to answer. |
| **HFC? Roll Call** | Net control asks everyone to check in. Everyone answers at once; about half a minute for a small net. |
| **Find** | Looks for a station and the best path to it. |
| **Get file** | Asks the net for a file. Up to 4 stations can send it at once. |
| **Connect** | Manual connection, if you want one. It turns into a red **Disconnect** while you're linked, and a green **CONNECTED** banner shows who you're connected to. |
| **EMERGENCY** | Puts your station first in line to transmit. |
| **Updates** | Looks for a newer HF Courier and asks before installing it. |
| **Network ON / OFF** | ON: your station helps the net by itself (answers roll calls, relays, delivers). OFF: **nothing goes out unless you press something**; HF Courier asks you with a small pop-up instead. |
| **Forward (red number)** | Traffic other stations sent through you, waiting for you to click Forward (when Network is OFF). While file traffic is resting (cooldown), it counts down; click it to send now anyway. |
| **Outbox** | Your messages: waiting, sending, or held. |
| **Partial files** | Files you only got part of. **Get missing blocks** asks for the rest. |
| **Forms** | FLMSG forms you received. **Open in FLMSG** opens them. |
| **Ch 3-4** | Turns on two extra channels (see below). |
| **Report a problem** | Write what happened; HF Courier saves a zip with the log. Send it to K7VDA on Telegram. |

## How it behaves on the air

* **It listens before it talks.** It never transmits on top of another station.
* **It's quick.** On a quiet channel it keys up right away when you press a button. If someone is talking, it waits for them, then a few seconds at most.
* **It stays quiet.** It only transmits to move traffic someone asked for. A Call Out heard by ten stations doesn't make ten radios answer. If one of them holds traffic for you, it sends it within a few seconds.
* **You decide.** HF Courier listens first and waits for a clear channel, but it never stops you from transmitting. If the frequency is busy when you press a button, it asks right away: **Transmit anyway** or **Keep waiting**.
* **Through JS8Call:** HF Courier checks that the frequency is inside your band privileges before sending anything to JS8Call. If it isn't, a friendly reminder shows: **Send anyway** or **Cancel**.

* **Colors:** Settings > Station > Theme has ten dark, low-glare color themes.

## Network OFF: HF Courier asks first

With Network OFF, HF Courier never transmits on its own. When it would have, a small window asks you:

* **Check in?** when a roll call starts (you have a minute to say yes).
* **Send now?** when a station you hold traffic for asks for it or is heard on the air.
* **Resume?** when a file was cut off part way.

It still answers a station that calls **you**, so people can always reach you.

## Limits (to protect your radio)

Long data runs heat up a radio's final amplifier. **Settings > Limits** (also in the New Message window):

| Limit | Default |
|---|---|
| Minimum signal for sending files | -5 dB |
| Longest time sending one file | 7 minutes |
| Biggest file | 5 KB |
| Rest between file transfers | 5 minutes |
| Most time transmitting in any 10 minutes | 50% |

Texts, Call Outs, check-ins and EMERGENCY are never held back. Only files wait.

* **Already there?** Before sending a file, HF Courier asks the other station if it already has it. If it does, the file isn't sent, and a pop-up tells you how much air time that saved.
* **Cut off?** A file stopped by the time limit (or a lost link) picks up where it stopped later, instead of starting over.

## Channels

HF Courier uses up to four 500 Hz channels inside a normal radio's 2.4 kHz receive filter:

| Channel | Audio | When |
|---|---|---|
| 1 | 600 Hz | always |
| 2 (main) | 1200 Hz | always: calls, Call Outs and roll calls happen here |
| 3 | 1800 Hz | only with **Ch 3-4** ON |
| 4 | 2400 Hz | only with **Ch 3-4** ON |

Two transfers can run at the same time on different channels. If your radio's filter can't hear a channel, HF Courier notices and leaves that channel out.

## Messages that can't be delivered yet

* The message is **held** (24 hours by default) and your Call Outs let the net know.
* If another station can reach the destination, it offers to carry it.
* When the destination comes back on the air, it picks the message up.
* Once delivered, every station holding a copy is told, so it's never sent twice.

## Forms (FLMSG)

* **To send a form:** make it in FLMSG, save it, then attach the saved file to a New Message. It arrives exact.
* **Forms you receive** are listed under **Forms**, with **Open in FLMSG**.

## Practice without a radio

* **LAN test mode:** test between computers on your home network, without going on the air.
* **Virtual Net:** a simulator with a map, many virtual stations and real band conditions. Good for learning the buttons.

## Rules

* HF Courier checks your frequency and license class before every transmission and won't transmit outside the data segments. It works with **FCC** and **Canadian** rules.
* It sends your callsign in every transmission.
* It never encrypts anything. **What you send is your responsibility**: don't send encrypted files.

## If something seems wrong

* Read the log window. It usually says what HF Courier is waiting for and why.
* Check that flrig is running and the radio is in USB-D/DATA mode.
* Make sure your sound card is set for both input and output in Settings.
* Click **Report a problem**, write a few lines, save the zip, and send it to K7VDA on Telegram.
* Or ask in your group.
