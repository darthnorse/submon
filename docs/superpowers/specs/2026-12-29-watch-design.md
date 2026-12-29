# Watch a subtitle with its video

Status: approved by the owner, 2026-12-29. They chose short clips and the buttons *Earlier* and *Later*, and asked for clips with speech in them. What is marked "my call" was not discussed.

## Intent

SubMon asks the owner about a subtitle whose timing it could not confirm. Until now the only way to answer is to save it, find the film and play it. *Watch* shows three short clips with the subtitle on the picture, so that the owner sees in half a minute whether it fits, and can put it right on the spot.

**Done when**, on a phone and at a desk, the owner can open the question of a batch, watch three clips with speech in them, move the text until it fits, save it that way and undo it, with nothing written to the library before *Save*.

## Non-goals

- A player for whole videos, or for anything other than judging a subtitle.
- Correcting a text that drifts. *Earlier* and *Later* move all lines by the same time.
- Editing words or single lines.
- Clips of results that were not downloaded yet, as each costs a download.

It has failed, even if it runs, when a subtitle that fits looks wrong here or the other way round, when it saves another timing than the one that was shown, or when it slows down what the media server is playing.

## Approaches

1. **Short clips made by FFmpeg, the text drawn by the page (chosen by the owner).** Plays on an iPhone whatever the video is made of, reads only a part of the file, and the text can be moved without making the clip again.
2. Sound and text only. Quicker to make, but hard to judge in a language one does not speak.
3. Open the video in the media server. Little work, but the subtitle has to be saved first.

Within 1, burning the text into the picture was rejected: every move would need a new clip.

## Where it is

- In the question about a download, beside *Save it anyway* and *Discard*, on the page of the title and in Activity, for every question and not only that about timing.
- At a text subtitle beside a video, next to *Check timing*. Also at one that SubMon saved.
- Not for a text inside a video, nor for one that only the media server has. (my call)

## What the owner sees

It opens in a window over the page, somewhat smaller than the screen, so that the page stays visible around it, on a phone too. (owner) It holds everything: the picture at the top, the controls below it, then *Save* and *Discard*, or *Correct the timing*. On a phone in portrait all of that fits without scrolling. Closing it without a choice changes nothing, the question stays, and the page is where it was. The list behind it can change meanwhile without moving the window.

- The picture, with the lines of the subtitle on it as they come. Below it *Start*, *Middle* and *End*, the time in the video, and *Another moment*.
- *Earlier* and *Later* move the text by 0.1 s, and two more buttons by 1 s. Beside them stands how far it was moved, with *Reset*. The move is the same for all three clips.
- Where SubMon has a likely correction, a choice of *As it was found* and *Corrected*. The buttons then move what is chosen. It begins with *Corrected*. (my call)
- A line that is on the screen for longer than a clip or has no text in it changes nothing. If no line falls into a clip that has speech: "There is speech here, but this subtitle has no text for it."
- Saving says what it saves: *Save it anyway* while nothing was moved, else *Save with the text 1.3 s later*.
- At a subtitle that is saved already, the button is *Correct the timing*. It is hidden where SubMon may not save, and while nothing was moved.

The first clip plays as soon as it is ready, while the others are being made. Sound is on, as the owner tapped *Watch*; if the browser refuses that, the picture waits for a tap.

## Choosing the moments

The subtitle is what is in doubt, so its times are never used. The speech detector that checks the timing listens to the sound.

- The places are about 10, 50 and 85 % into the video, which leaves out opening and closing credits. (my call)
- From each place SubMon listens to pieces of 2 minutes, at most three, and stops at the first with a good moment: 20 s with speech in 30 to 80 % of them. Without one it takes the 20 s with the most speech, if that is at least 3 s; otherwise there is no clip there, and the page says so.
- The clip begins 1 s before a line of speech, not in the middle of one.
- *Another moment* goes on listening from the end of the last one, and starts again at the place once it reaches the next.
- A video that is shorter than 3 minutes gets one clip.
- No sound, or none that can be read: clips at the three places all the same, with a word that SubMon could not listen for speech.

The detector can take singing or a crowd for speech. *Another moment* is the answer to that.

## Making a clip

- H.264 and AAC in an MP4, at most 480 lines, 8 bits, two channels. Films in HDR are only converted plainly, so their colours look pale. Only the timing is judged here.
- Of the sound track that the timing check uses.
- **The times must be exactly those of the media server.** Sound, picture and text are placed as `media.py` and `sync` do it: from the start of the picture, with the delay of the sound track. This has a test of its own, with a video whose streams start at different times: a flash and a beep at a known time are in the clip at that time, within 0.05 s.
- One clip at a time, each with two threads. It begins at once, beside whatever check or download is running, and never waits for that queue: the owner is there and looking, and a check can take minutes. So for a moment two videos can be read at once, which the checks otherwise avoid. That is accepted, as a clip reads only a few minutes of its video. (my call)
- Two threads and one clip at a time are what protects the media server. A low priority would only count inside SubMon's own container. Whether playback suffers is tried once on the owner's server, during a film, before this counts as done.
- Measured on the development machine, 8 threads, artificial videos: 1 s for a clip from 1080p, 6 to 14 s from 4K HEVC at 40 Mbit/s with 8 to 2 threads. Listening to 2 minutes took 0.6 s with the file in memory. From a hard disk the reading is added, about 5 s for 2 minutes at 60 Mbit/s. The owner's server was not measured.
- A clip that takes longer than a minute is given up, with a word why.

Clips lie in a folder below `/config`, not in `/tmp`, which can be memory. They belong to the version of the video, not to the subtitle, so that the next subtitle for it uses them again. All are deleted an hour after they were last asked for, at the start of SubMon, and the oldest when there are more than 200 MB.

## Saving a moved text

- A download: its answer gets a shift. The text that is saved is the chosen one with that shift, made by the code that makes corrections today. The language is as it was detected. Save, name and undo stay as they are.
- A subtitle that is there: the same way as *Correct* after a timing check, with the original kept and *Undo*. If the file changed since the page showed it, nothing is saved.
- Activity says "You moved the text 1.3 seconds later." The automation leaves such a subtitle alone from then on, like one that the owner undid.
- Up to 10 minutes either way are accepted. A line that would begin before the start of the video begins at 0. (my call)
- The text that the owner found right does not count as a confirmed timing for other episodes. (my call)

## When something is away

| Case | What happens |
| --- | --- |
| The disk or share is away | It says so, and *Watch* can be tapped again. The question stays. |
| The video was replaced meanwhile | Its clips are thrown away. A question about the old one ends as it does today. |
| The question was answered on another device | The window says so, and its buttons for saving go. |
| FFmpeg cannot read the video | It says so. *Save it anyway* and *Discard* stay. |
| Restart | Clips are gone and are made again when asked for. |

## Safety

Reading a video needs the session, like every other address. The API gets an id and a place, never a path or a time from the page that ends in a command unchecked. The text of a subtitle is untrusted: it is shown as plain text, without its markup.

## Left to the builder

Names of the addresses, how the page learns that a clip is ready, where the queue of the clips lives, and the look of the controls within the style of the other pages.
