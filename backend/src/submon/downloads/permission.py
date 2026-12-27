import logging
import threading
from collections.abc import Sequence
from pathlib import Path

from submon.files.journal import Journal
from submon.files.primitives import DiskFull, FileOpError, NoPermission, ReadOnlyFolder
from submon.files.service import FileService
from submon.library.roots import WriteProblem

_log = logging.getLogger(__name__)


class LibraryFiles:
    """The file service of each library folder, for the API, which may not import that itself."""

    def __init__(self, journals: Path) -> None:
        self._journals = journals

    def why_not_writable(self, root_id: int, folder: Path) -> WriteProblem | None:
        """Tries it with a file, which is removed again."""
        try:
            self._service(root_id, folder).can_write(folder)
        except ReadOnlyFolder:
            return "folder_read_only"
        except NoPermission:
            return "folder_not_permitted"
        except DiskFull:
            return "disk_full"
        except FileOpError as error:
            _log.warning("Library folder %s cannot be written: %s", root_id, error)
            return "folder_not_writable"
        return None

    def recover(self, roots: Sequence[tuple[int, Path]]) -> None:
        """Finishes what was interrupted, each folder apart: one can be on a share that never answers."""
        for root_id, folder in roots:
            if self._folder(root_id).is_dir():
                threading.Thread(
                    target=self._recover, args=(root_id, folder), name="recover", daemon=True
                ).start()

    def _recover(self, root_id: int, folder: Path) -> None:
        try:
            self._service(root_id, folder).recover()
        except FileOpError, OSError, ValueError:
            _log.warning("What was interrupted in library folder %s is still open", root_id, exc_info=True)

    def _service(self, root_id: int, folder: Path) -> FileService:
        return FileService(folder, Journal(self._folder(root_id)))

    def _folder(self, root_id: int) -> Path:
        # One for each, because recovery holds up everything else that uses the same journal.
        return self._journals / str(root_id)
