# A menu on each row, and Watch for every text subtitle

Status: approved by the owner on 2026-12-29. *Correct timing* was their wish after that; how it works here is a proposal that they see with the plan. They asked for *Watch* on every movie and episode and suggested a "…" menu; the order (menu first, then subtitles inside the video) was proposed to them. What is marked "my call" was not discussed.

## Intent

*Watch* works, but it is only beside text subtitles that are files of their own, on the page of a movie or in the details of an episode. The owner wants it wherever a movie or an episode is listed, together with the other things one now opens the page for.

**Done when**, on a phone and at a desk, the owner can open *Watch* from the row of a movie or an episode in two taps, switch between its subtitles in the window, and watch a text subtitle that is inside the video.

## Non-goals

- Subtitles made of pictures, and those that only the media server has. Neither has *Watch*.
- Changing a video file. A subtitle inside it can be watched, not moved.
- Saving a moved copy of a subtitle inside the video as a file beside it. Possible later.
- Menus in Coverage, Activity and the search.

It has failed, even if it runs, when a tap on "…" also opens or ticks the row, when the lists get slower to scroll, or when watching a subtitle inside a large film reads the whole film.

## Approaches

1. **One "…" at the end of each row (the owner's idea, chosen).** Finds room for more later, and the row stays calm.
2. A *Watch* button on each row. One tap less, but one more button on hundreds of rows, and nothing for the other actions.
3. Only make *Watch* more visible on the page of the title. Least work, but does not answer the wish.

## The menu

| | Movie | Show | Episode |
| --- | --- | --- | --- |
| Watch | yes | | yes |
| Get missing subtitles | yes | yes | yes |
| Correct timing | yes | | yes |
| Scan now | yes | yes | |

- What cannot be done is left out: *Watch* without a text subtitle, *Get missing subtitles* with nothing missing, *Correct timing* without a text subtitle beside the video. Where nothing is left, the menu says so.
- No *Scan now* for an episode: a scan is of the folders of the whole show, whose page has the button. (my call)
- *Get missing subtitles* opens the question that is there now. For an episode it is about that one only. The server knows only titles and seasons so far, so this is new there.
- *Correct timing* compares every text subtitle beside the video with it anew, also one that was corrected before, and corrects those where the answer is sure. The original is kept, and *Undo* is where it is now. (the owner's wish)
- What is only likely is not changed: it waits on the page of the title with *Use this correction*, as now. Nor is a subtitle that several videos share, as that could spoil it for the others. (my call)
- Where SubMon may not save, the entry is *Check timing* and only checks. (my call)
- What came of an entry is told in the place of the menu, with a link to where the answers are, and stays until it is closed. (my call)
- The Library does not know the subtitles of a movie. The menu opens at once and loads them then, so the list stays as fast as it is.
- At a desk it opens below the button, and upwards near the end of the window. On a phone it comes from the bottom of the screen, as the list in Coverage does, with rows of at least 44 px. The button is 44 px there too.
- Keyboard: in both lists, the right arrow key goes to the button. In the menu the arrow keys move, Escape closes it and gives the focus back.

## The window

- Opened from a menu, it has a choice of subtitles at the top when there are several: the language, and what tells two of one language apart (forced, for the hearing impaired, inside the video, the name of the file). It begins with the first language of the profile that has one. (my call)
- When a movie has several files, the choice names the file too. (my call)
- Changing the subtitle keeps the clip and the moment, so that two can be compared. How far each was moved is kept for each while the window is open, and the button saves only the one that is shown.
- Opened from a question or from *Watch* beside a subtitle, it stays as it is now.

## Subtitles inside the video

- They are spread over the whole file, so reading one in full means reading the film, which took minutes for large ones. SubMon reads only the lines around the clip, in the same step that makes the clip, for all text subtitles of the video at once. Changing the language then costs nothing.
- A line that began long before the clip can be missing. SubMon reads from 30 s before it, which is longer than any line of speech. (my call)
- In place of the buttons to move the text stands: "This subtitle is inside the video, which SubMon does not change." If its timing is wrong, the owner can get another one.

## Order

1. The menu, with all actions, and the choice in the window for the subtitles beside the video.
2. Subtitles inside the video.

Each is finished, tested and usable by itself. No migration is expected.

## Risks

- FFmpeg can place lines wrongly when it begins in the middle of a file, or read on to the end. Settled by trial on 2026-12-29; the form that does neither is in the plan.
- One more column on a phone of 320 px. The name of the title gets less room and wraps.
