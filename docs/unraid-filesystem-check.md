# Check file changes on unRAID

unRAID combines several disks into one user share, and such a share may not support every way of moving a file.
This check finds out whether SubMon can rename, replace and undo subtitle files there without ever overwriting
one, even if it is killed halfway.

It uses **only an empty folder that you create**. It stops without changing anything if the folder is not empty,
it has no network access, and it removes what it made.

## Run it

Open the unRAID terminal. Replace `media` with the name of the share that holds your films.

1. Create an empty folder:

   ```sh
   mkdir /mnt/user/media/submon-check && chown 99:100 /mnt/user/media/submon-check
   ```

2. Download the check:

   ```sh
   curl -fsSL -o /tmp/fs_check.pyz https://raw.githubusercontent.com/darthnorse/submon/stage-0/spike/fs_check.pyz
   ```

3. Run it. The first time, Docker also downloads Python, about 45 MB.

   ```sh
   docker run --rm --network none --user 99:100 -v /mnt/user/media/submon-check:/check -v /tmp/fs_check.pyz:/fs_check.pyz:ro python:3.14-slim python /fs_check.pyz /check
   ```

4. Copy the result, which looks like this:

   ```json
   {
     "filesystem": "fuse.shfs",
     "move_method": "claim",
     "checks": {"create": "pass", "rename": "pass", "replace": "pass", "rollback": "pass", "kill_and_recover": "pass", "race": "pass"}
   }
   ```

5. Remove the empty folder:

   ```sh
   rmdir /mnt/user/media/submon-check
   ```

## Also check moves between disks

A share can keep an existing subtitle on an array disk while new files go to the cache drive. To try that, repeat steps
1 to 3 with the same folder on one array disk as well. Replace `disk1` with a disk that already holds part of the share.

```sh
mkdir -p /mnt/user/media/submon-check /mnt/disk1/media/submon-check
chown 99:100 /mnt/user/media/submon-check /mnt/disk1/media/submon-check
docker run --rm --network none --user 99:100 -v /mnt/user/media/submon-check:/check -v /mnt/disk1/media/submon-check:/disk -v /tmp/fs_check.pyz:/fs_check.pyz:ro python:3.14-slim python /fs_check.pyz /check --disk-folder /disk
rmdir /mnt/user/media/submon-check; rmdir /mnt/disk1/media/submon-check 2>/dev/null
```

The result has one more line, `between_disks`. "Not tested: new files go to the same disk" means that you should try
another disk.

## Read the result

- **Every check says `pass`**: SubMon can change files safely on that share.
- **A check says `FAIL`**, or `move_method` starts with `none`: SubMon must not change files there yet. Share the
  result so the cause can be found.
- **"Give an existing, empty folder"**: the folder is missing or has something in it. Nothing was changed.

Folder and file names from your library never appear in the result.
