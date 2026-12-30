# Missing subtitles of the older videos

Status: approved by the owner, 2026-12-30.

## Intent

What SubMon does for a new video, it also does for those that were there before: get what is missing, confirm language and timing, save. It works through the library by itself, newest first, over days or weeks, and new videos and the owner always go first.

**Done when** a browser test with the fake subtitle site shows a folder with older videos being switched on, worked through newest first and finished, with a new episode that comes in between served first, and it goes on by itself after a restart, a used-up allowance and a disk that is away. A test with 60,000 videos shows that the pages and the choice of the next video stay fast.

## Non-goals

- Comparing the timing of subtitles that are there already. Each comparison reads the video, so for a whole library this keeps the disks busy for weeks and corrects what nobody complained about. *Correct timing* does it for one title. It can become a step of its own.
- Better versions of subtitles that count already.
- An order by what is being watched. SubMon does not read the watch history.

It has failed, even if it runs, when a new episode waits because of older videos, when it saves a wrong subtitle, or when it leaves the owner a pile of questions.

## Decided by the owner, 2026-12-30

Off until switched on for each library folder. New videos first. The same checks. What is unsure goes to *For you*, and everything can be undone. Progress in Activity. Newest first.

## How it goes

| Step | Rule |
| --- | --- |
| Switch | A second box below "Get subtitles for new videos by itself": "Also for the videos that were there before", with how many of them lack something. It needs the first one, and goes off with it. |
| Which videos | Those that the switch for new videos passed over, also the ones the owner left out as too many. Only what the server has identified and whose tracks are read. |
| Order | By the date of the file, newest first, over all folders that are switched on. SubMon first saw the whole library on one day, so its own date says nothing. |
| When | One video at a time, only while nothing waits for the owner and no new video can be worked on. |
| Missing | As now: up to five subtitles for a gap, and one is saved only with language and timing confirmed. |
| Unsure | The best is put to the owner at once, as there is no reason to wait a day. It goes on with the next video meanwhile. |
| Not found | Again after 30 days, then every 90 days. What nobody made for an old film in years is not there tomorrow. |
| Another language in the profile | Its gaps join by themselves. |
| Switched off | What waits ends. What was saved and the open questions stay. |

**The allowance.** The reserve of 20 for downloads by hand stays. The older videos leave another 50 for new ones, so they stop at 70 left. On a small account they stop at half of what it allows in a day. A site without a limit is used all day. Without this, the older videos would use up the day in the morning, and the episode of the evening would wait until the next.

**Questions.** There can be hundreds. They stand in the list of the older videos and are counted there, but not in the number at *Downloads*, which stays for what is new and what was asked for by hand.

## In Activity

Each folder has a second entry, "Older videos in Films", after the one for new videos. It says how many subtitles were saved, how many wait for the owner, how many were not found and how many are left. After a full day it also says about how long the rest takes, from the pace of the last seven days, and before that nothing. It has the same tabs and links to the movies and episodes as the others.

## Shape

- A standing batch of its own for each folder. The steps that search, fetch, check, save and undo are those that are there.
- Migration `0009`: on `root`, since when the older videos are included; on `batch`, whether it is the one for older videos. Which videos were taken up is in the rows of that batch, apart from `automatic_version`, as that one also starts the comparison of subtitles beside it. 0001 to 0008 stay as they are.
- Videos are taken up one by one, never the whole library at once. What is left is counted from the coverage, not from rows made in advance.
- `standing.py` gets the second set of waits, `accounts.py` the higher mark, `batches.py` the order: the owner, new videos, older videos.
- No index for the choice of the next video: measured with 60,000 videos, it takes at most 84 ms without one, and one on the date of the file made it slower.

## Risks

- Every download is compared with the sound of its video, so a disk is awake while this goes on. The pause in the settings stops it, and the switch is for each folder. Hours of the day in which it may work are left out until someone misses them.
- The date of a file can be that of the release and not of its arrival. Then the order is by release, which is still newest first.
- Sites without a stated limit can still set one. A refusal holds the site as it does now.

## Order of work

1. The switch, taking up in order, the waits and the marks. 2. Activity: the entry, what is left and how long. 3. The browser test of the whole way, and the test with 60,000 videos.

One review after 1, as it decides what is downloaded and when, and one of the fixes. Fake site only while building. On the real library the owner begins with one folder.
