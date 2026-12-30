# Install SubMon

SubMon shows which subtitles your films and series have, and can get one that is missing. Every example here gives it
your videos read-only, so it can only look. To let it save subtitles, see
[Get missing subtitles](#get-missing-subtitles). You need Docker and a Plex, Jellyfin or Emby server.

There is no release yet, so Docker builds SubMon on your machine. That takes a few minutes and about 2 GB of disk space,
of which the image keeps about 700 MB. It runs on 64-bit Intel and AMD machines. If you want to help test, there is
also a [test version](#test-version) that needs no build.

The examples expect your videos in a share named `media`. If you have several shares, such as `Movies` and `TVShows`,
each section shows how to give SubMon all of them. They have to be **the same shares your media server uses**: SubMon
finds each video by the place your media server gives for it.

## unRAID

Open the terminal of unRAID and paste this. It builds SubMon in an empty temporary folder:

```sh
cd "$(mktemp -d)"
curl -L https://github.com/darthnorse/submon/archive/refs/heads/main.tar.gz | tar xz --strip-components=1
docker build --no-cache-filter app --tag submon .
```

`--no-cache-filter app` fetches the newest FFmpeg, which reads your videos. Without it, Docker would keep the one of
the first build at each update, with every security hole that was closed since.

Then this starts it:

```sh
mkdir -p /mnt/user/appdata/submon
chown 99:100 /mnt/user/appdata/submon
docker run --detach --name submon --restart unless-stopped --stop-timeout 30 \
  --read-only --cap-drop ALL --security-opt no-new-privileges \
  --publish 8383:8383 \
  --env TZ="$(sed -n 's/^timeZone="\([^"]*\)".*/\1/p' /boot/config/ident.cfg)" \
  --mount type=bind,src=/mnt/user/appdata/submon,dst=/config \
  --mount type=bind,src=/mnt/user/media,dst=/media,readonly \
  submon
```

**Several shares:** replace the line with `/mnt/user/media` by one line for each share, all below `/media`:

```sh
  --mount type=bind,src=/mnt/user/Movies,dst=/media/Movies,readonly \
  --mount type=bind,src=/mnt/user/TVShows,dst=/media/TVShows,readonly \
```

SubMon is now on the Docker page, where you can start and stop it. Keep `appdata` on a disk or pool of the server
itself, never on a network share.

**Update:** paste the first block again, then `docker stop submon && docker rm submon`. Then start it with **your own
command**, the one you used last: the block above has neither your shares nor your key for OpenSubtitles.com, and does
not let SubMon save. Your settings stay, as they are in `appdata`.

### With a Compose file

If you start your containers from Compose files, for example with DockMon, build the image with the first block above.
Then make the folder for the settings, as SubMon may not change its owner itself:

```sh
mkdir -p /mnt/user/appdata/submon
chown 99:100 /mnt/user/appdata/submon
```

This is the whole Compose file. Change the time zone and the shares:

```yaml
services:
  submon:
    image: submon
    pull_policy: never
    container_name: submon
    restart: unless-stopped
    user: "99:100"
    ports:
      - "8383:8383"
    environment:
      TZ: Europe/Stockholm
    volumes:
      - /mnt/user/appdata/submon:/config
      - {type: bind, source: /mnt/user/Movies, target: /media/Movies, read_only: true, bind: {create_host_path: false}}
      - {type: bind, source: /mnt/user/TVShows, target: /media/TVShows, read_only: true, bind: {create_host_path: false}}
    read_only: true
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    stop_grace_period: 30s
```

With `create_host_path: false`, a mistyped share is an error. Otherwise Docker would make an empty share of that name.

**Update:** build the image again with the first block above, then recreate the container from **your own** Compose
file.

### Test version

`ghcr.io/darthnorse/submon:dev` is the version that is being tested before a release. It can have faults, and its
database is not made for going back to an older version. To use it in the Compose file above, change two lines and
leave out the build:

```yaml
    image: ghcr.io/darthnorse/submon:dev
    pull_policy: always
```

**Update:** recreate the container. Docker then gets the newest test version by itself.

## Docker Compose

You need Git and Docker with Compose. Change the line with `MEDIA` if your videos are somewhere else:

```sh
git clone https://github.com/darthnorse/submon.git
cd submon
cat > .env <<END
MEDIA=/mnt/media
TZ=$(timedatectl show --property=Timezone --value)
END
docker compose up --detach --build
```

**Several folders:** if your videos are in different places, write them into a file `compose.override.yaml` beside
`compose.yaml`, each below `/media`. They then replace `MEDIA`, but its line has to stay in `.env`:

```yaml
services:
  submon:
    volumes: !override
      - config:/config
      - {type: bind, source: /mnt/movies, target: /media/movies, read_only: true, bind: {create_host_path: false}}
      - {type: bind, source: /srv/series, target: /media/series, read_only: true, bind: {create_host_path: false}}
```

Then run `docker compose up --detach`.

**Update:** in the same folder, run this. Your settings stay, as they are in a Docker volume.

```sh
git pull && docker build --no-cache-filter app --tag submon . && docker compose up --detach
```

`docker compose up --detach --build` works too, but it keeps the FFmpeg of the first build. FFmpeg reads your videos, so
its security updates matter, and only `--no-cache-filter app` brings them.

These lines can be added to `.env`. Run `docker compose up --detach` after a change:

| Line | What it does |
| --- | --- |
| `PORT=8484` | Opens SubMon on another port than 8383 |
| `TZ=Europe/Stockholm` | Your time zone. Without it, a new day begins at midnight UTC |
| `TRUSTED_PROXIES=192.168.1.5` | See [Behind a reverse proxy](#behind-a-reverse-proxy) |
| `RUN_AS=1000:1000` | See [SubMon cannot read the videos](#submon-cannot-read-the-videos) |
| `OPENSUBTITLES_KEY=…` | See [Get missing subtitles](#get-missing-subtitles) |
| `MEDIA_READ_ONLY=false` | See [Get missing subtitles](#get-missing-subtitles) |

## First start

1. Open SubMon by the **IP address** of the machine, such as `http://192.168.1.10:8383`. For safety, the first setup
   is refused under a name such as `submon.example.com`. Later, any name works.
2. Choose a password.
3. Connect your media server. Use its IP address too, not `localhost`, which inside a container is the container.
   - **Plex:** sign in with Plex. To use a token instead, follow
     [Plex's own guide](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/):
     open a film in the web app, choose *Get Info*, then *View XML*, and copy what follows `X-Plex-Token=` in the
     address. It must be the account that owns the server.
   - **Jellyfin:** sign in as an administrator, or open the *Dashboard*, then *API Keys*, and make a key.
   - **Emby:** sign in as an administrator, or open the settings of the server, then *API Keys*, and make a key.
4. SubMon suggests where it sees the folders of your libraries. You can add as many as you have. Everything you gave
   it is below `/media`: the folder `movies` of a share `media` is `/media/movies`, and one of several shares has its
   own name there, such as `/media/TVShows`.
5. Choose the languages you want.

## Get missing subtitles

SubMon searches one or more subtitle sites at once and saves a subtitle beside its video when you tap *Get*. It never
changes a video, and a download never replaces a file that is there. *Undo* removes what it saved. This takes four steps, in this order.

When you search, SubMon tells each site that is on what your media server says the video is, such as its title, its
number at IMDb or TheTVDB, the season and episode, and the language. OpenSubtitles.com also gets a fingerprint of the
file: 16 characters worked out from its size, its first 64 KB and its last 64 KB. By that, the site can tell which
subtitles were made for exactly this file. No part of the video and no name of a file or folder is sent.

### 1. Choose the sites

All are off until you turn them on. One is enough, and with several SubMon takes what fits best.

| Site | Has | Needs | Downloads a day |
|---|---|---|---|
| [OpenSubtitles.com](https://www.opensubtitles.com) | Films and series | An account, and a free one is enough | A few with a free account |
| [SubVault](https://www.subvault.tv) | Series | Nothing | No limit known |
| [SubDL](https://subdl.com) | Films and series | A free key from your account there | 50 with a free account |

**Only if you build SubMon yourself:** OpenSubtitles.com also wants a key that says which program asks. The ready image has the
one of SubMon in it. For your own build, sign in at the site, open *API consumers* in your profile, and make one.

### 2. Start SubMon with write access

SubMon can only save where Docker lets it write. Each share that you leave read-only stays safe from any change.

**unRAID, with the command:** add the line with your key, and take `,readonly` away at the shares. Then
run `docker stop submon && docker rm submon`, and the whole command again. Keep it for the next update:

```sh
  --env SUBMON_OPENSUBTITLES_KEY=your-key \
  --mount type=bind,src=/mnt/user/Movies,dst=/media/Movies \
  --mount type=bind,src=/mnt/user/TVShows,dst=/media/TVShows \
```

**unRAID, with a Compose file:** write `read_only: false` at the shares. The line with the key is only for your own build.
Then recreate the container:

```yaml
    environment:
      TZ: Europe/Stockholm
      SUBMON_OPENSUBTITLES_KEY: your-key
    volumes:
      - /mnt/user/appdata/submon:/config
      - {type: bind, source: /mnt/user/Movies, target: /media/Movies, read_only: false, bind: {create_host_path: false}}
      - {type: bind, source: /mnt/user/TVShows, target: /media/TVShows, read_only: false, bind: {create_host_path: false}}
```

**Docker Compose:** add these lines to `.env`, then run `docker compose up --detach`. If you have several folders in
`compose.override.yaml`, change `read_only: true` there instead of the second line:

```sh
OPENSUBTITLES_KEY=your-key
MEDIA_READ_ONLY=false
```

SubMon writes as user 99 and group 100, or as the one in `RUN_AS`. That user has to be allowed to write in the folders
of your videos.

On unRAID you can first [check how SubMon changes files](unraid-filesystem-check.md) in an empty test folder.

### 3. Turn the sites on

In SubMon, open *Settings*, then *Subtitle providers*, and turn on each site you want. SubMon tries the account or key
once to see that it works, and stores the password or key encrypted. *Turn off* keeps it for
the next time, and *Remove* deletes it. On the way from your browser to SubMon it crosses
your home network over plain HTTP, unless you open SubMon through [a proxy with HTTPS](#behind-a-reverse-proxy).

### 4. Allow each folder

Nothing is saved yet. Open *Settings*, then *Libraries*, and tick *SubMon may save subtitles here* at each folder where
you want it. SubMon tries it with a small file that it removes again, and says why if it cannot write there. Begin with
one folder if you like.

A film or an episode with a missing subtitle now has the button *Search*.

### Let SubMon do it for new videos

Under *Settings*, then *Libraries*, tick *Get subtitles for new videos by itself* at a folder. It is off until you do,
and counts for videos that come from then on. A new episode has its subtitles without a click, as soon as one of your
sites has one that fits:

- SubMon asks your media server for its newest videos every five minutes, so the server has to know the file first. It
  then waits until the file has not changed for 15 minutes.
- It saves a subtitle only when the language and the timing are confirmed. If there is none yet, it tries again after 1,
  3 and 8 hours, then every day for two weeks, then every week for three months. After a day it asks you about the best
  one it found.
- A subtitle that another program put beside the new video is compared with it. SubMon corrects its timing, or replaces it
  when that cannot be confirmed and another one surely fits. The original is kept, and *Undo* puts it back.
- When more than 100 new videos come at once in a folder, it asks you first.

*Activity*, then *Downloads*, shows what it got, what it could not find yet and when it tries again.

SubMon leaves 20 downloads of each day for you, and a quarter of them on a small account. You can change that under
*Settings*, then *Subtitle providers*. It counts for each site that says how many are left. SubDL does not, so there
SubMon can use up all of them.

### And for the videos that were there before

With that box ticked, tick *Also for the videos that were there before* below it. It says how many of them lack a
subtitle. SubMon then goes through them by itself, the newest file first:

- What you ask for and new videos go first. An older video is only begun when nothing else is to be done.
- 70 downloads of each day are kept for new videos and for you: your 20, and 50 more. On a small account that is half
  of them. So a large library takes weeks or months, and *Activity* says about how long.
- When nothing surely fits, it asks you about the best one it found at once. It tries again after 30 days, then every 90
  days.
- It never changes a subtitle that is already beside an older video.

You can untick it at any time. When you tick it again, SubMon goes on where it was.

### When the timing is checked

SubMon compares each subtitle it downloads with the video and moves the text when it comes too early or too late. For
that it can read the whole video, which takes minutes for a large one on a slow disk. In *Settings*, then *Reading*, you
can turn that off for all downloads, or only for those that the site knows for exactly your file. A subtitle that was
saved without it says *Timing not checked when it was saved*. Its language is checked in any case.

### When your media server downloads subtitles too

Plex keeps the subtitles it downloads in its own storage, not beside the video. Jellyfin and Emby do the same unless the
library is set to save them with the media. SubMon asks the server for them where a language would otherwise be missing,
and checks their language and timing. One that is right counts, and the page of the title says *In Plex only*. One that
is wrong does not, so SubMon can get a better one. Only that server can show such a subtitle, and SubMon cannot correct
or remove it.

It is simplest to let one program download. If that is to be SubMon, switch it off in your media server.

### When you replace a video

SubMon looks at all folders every night, unless you changed that in the settings. To have it notice at once, press *Scan now* on the page of the title, which
looks only at its own folders. Subtitles with the name of the old file are no longer counted. One that has the name of
the new video but was there before it is still counted, and the page says that its timing may no longer fit.

### Check the timing of any subtitle

Every text subtitle beside a video has the button *Check timing* on the page of the title, also those that SubMon did
not save. The check only reads, and says whether the text fits, or by how much it is off. When it is off, *Correct it*
changes the times in the file, and the text stays as it is. A file in UTF-16 becomes UTF-8. SubMon replaces no other
file that is there, except [beside new videos](#let-submon-do-it-for-new-videos) when you allow that.

SubMon keeps the original beside the new file, under a hidden name such as `.submon-0123abcd.bak`, which media servers
do not list. *Undo the correction* puts it back, unless the corrected file was changed meanwhile. SubMon never deletes
an original. You can delete it yourself when you are happy with the correction, which then can no longer be undone.

### Watch a subtitle on its video

*Watch* shows 20 seconds of the video with the subtitle on it. It is there for every text subtitle beside a video or
inside it, and when SubMon asks you about a download. One inside the video can only be watched: SubMon never changes
your videos. The clip comes from the start, the middle or the end of the video, at a moment
where somebody speaks. If the text comes too early or too late, move it with *Earlier* and *Later* until it fits, and
save it that way. Look at the middle and the end too: when the text fits at the start only, moving it does not help.

Nothing in your library changes before you save, and *Undo* takes it back. The first clip of a large film can take a
while, as SubMon has to listen for speech first. The picture is small, and the colours of an HDR film look pale. The
clips are kept in `/config/clips` for an hour and take 200 MB at most.

If your media server does not show a new subtitle at once, let it scan its library.

## Good to know

### Network folders

If your videos are on another machine, mount its share before SubMon starts, and restart SubMon after mounting it
again. When that machine is off:

- SubMon says that the folder is unavailable. It forgets nothing, and goes on when the folder is back.
- Some network folders do not fail, but never answer. SubMon then waits 10 seconds for a check of a folder and says
  that it did not answer in time. A scan of that folder waits until it answers, and other scans wait behind it.
- After eight checks that never got an answer, SubMon refuses to check any folder, also healthy ones. This ends when
  the folder answers or SubMon restarts. If the restart hangs too, bring the other machine back or unmount its share.

### Backup

SubMon backs up its database before an upgrade changes it. To make a backup yourself:

```sh
docker exec submon submon backup          # unRAID
docker compose exec submon submon backup  # Compose
```

On unRAID it is in `/mnt/user/appdata/submon/backups`. With Compose, this copies all backups into the current folder:

```sh
docker compose cp submon:/config/backups .
```

The sign-in for your media server and the passwords and keys of the subtitle sites are stored encrypted. Their key is the
file `secret.key` beside the database, and it is **not in the backups**. Without the key everything else is still there,
and you enter them again.

### Keep the key somewhere else

Whoever can read the whole `/config` folder has both the encrypted sign-in and its key. You can keep the key apart.
It is a file of exactly 32 random bytes, not a text. SubMon must be able to read it. If you do this after the first
start, sign in to the media server again, and enter the accounts and keys of the subtitle sites again.

With Compose, in the folder `submon`. The first line refuses to replace a key that is there already, as nothing could be
read without it:

```sh
(umask 077; set -C; head -c 32 /dev/urandom > submon.key)
sudo chown 99:100 submon.key
sudo chmod 400 submon.key
cat > compose.override.yaml <<END
services:
  submon:
    environment:
      SUBMON_KEY_FILE: /run/submon.key
    volumes:
      - ./submon.key:/run/submon.key:ro
END
docker compose up --detach
```

If you already have a `compose.override.yaml` for several folders, this would replace it. Add the lines with
`submon.key` and `SUBMON_KEY_FILE` to that file yourself instead.

On unRAID, make the file the same way in a folder that is not in `appdata`, and add
`--env SUBMON_KEY_FILE=/run/submon.key` and a `--mount` for the file to the command that starts SubMon.

### Behind a reverse proxy

SubMon slows down whoever enters wrong passwords. Behind a proxy all visitors seem to be one, so tell SubMon the
address of the proxy: `TRUSTED_PROXIES` in `.env`, or `--env SUBMON_TRUSTED_PROXIES=192.168.1.5` on unRAID. Name **only
the proxy, never a whole network**: every address in it could pretend to be somebody else. If the proxy is a container
too, give it a fixed address. Do the first setup through the IP address, not through the proxy.

Do not open SubMon to the internet without a proxy that uses HTTPS.

### SubMon cannot read the videos

SubMon runs as user 99 and group 100, the usual ones on unRAID. If only another user can read your videos, look up its
numbers with `id` and write them into `.env`, such as `RUN_AS=1000:1000`. If SubMon has run before, give its
settings to that user as well:

```sh
docker compose down
docker compose run --rm --user 0 --cap-add ALL --entrypoint sh submon -c 'chown -R "$0" /config' "$(sed -n 's/^RUN_AS=//p' .env)"
docker compose up --detach
```

### Forgotten password

```sh
docker exec --interactive --tty submon submon reset-password  # unRAID
docker compose exec submon submon reset-password              # Compose
```

### Licences

SubMon is under the MIT licence. The folder `/licenses` in the image has the texts for everything in it. FFmpeg is
Debian's build, under the GPL; `/licenses/ffmpeg` says how it was built and where its source is.
