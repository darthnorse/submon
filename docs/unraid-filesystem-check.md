# Check file changes on unRAID

unRAID combines several disks into one user share, and such a share may not support every way of moving a file.
This check finds out whether SubMon can rename, replace and undo subtitle files there without ever overwriting
one, even if it is killed halfway.

It uses **only an empty folder that it creates** in the share, and the same folder on one array disk. It stops
without changing anything if that folder exists already, it has no network access, and it removes what it made.

## Run it

Open the unRAID terminal and paste all of this. `media` in the second line is the name of the share that holds your
films; change it there if yours has another name. The first time, Docker also downloads Python, about 45 MB.

```sh
(
share=media
set -e
check=/mnt/user/$share/submon-check
disk=$(ls -d /mnt/disk[0-9]*/"$share" 2>/dev/null | head -n 1)
curl -fsSL -o /tmp/fs_check.pyz https://raw.githubusercontent.com/darthnorse/submon/main/spike/fs_check.pyz
mkdir "$check"
trap 'rmdir "$check"; [ -z "$disk" ] || rmdir "$disk/submon-check" 2>/dev/null || true' EXIT
[ -z "$disk" ] || mkdir -p "$disk/submon-check"
chown 99:100 "$check" ${disk:+"$disk/submon-check"}
docker run --rm --network none --user 99:100 -v "$check":/check ${disk:+-v "$disk/submon-check":/disk} \
  -v /tmp/fs_check.pyz:/fs_check.pyz:ro python:3.14-slim python /fs_check.pyz /check ${disk:+--disk-folder /disk}
)
```

The result looks like this:

```json
{
  "filesystem": "fuse.shfs",
  "move_method": "claim",
  "checks": {
    "create": "pass", "rename": "pass", "replace": "pass", "rollback": "pass", "kill_and_recover": "pass",
    "write_test": "pass", "swapped_folder": "pass", "race": "pass", "between_disks": "pass"
  }
}
```

`swapped_folder` swaps the folder for a link to another one in the middle of a change: nothing may change there.
`between_disks` has a file on an array disk while new files go to the cache drive. "Not tested: new files go to the
same disk" is no failure: the share then has no cache drive, or uses that disk for new files.

## Read the result

- **Every check says `pass`**: SubMon can change files safely on that share.
- **A check says `FAIL`**, or `move_method` starts with `none`: SubMon must not change files there yet. Share the
  result so the cause can be found.
- **"Give an existing, empty folder"**: the folder is missing or has something in it. Nothing was changed.

Folder and file names from your library never appear in the result.
