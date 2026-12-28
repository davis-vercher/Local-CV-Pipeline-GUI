"""Bounded-memory hashing of encoded bytes and cancellable identical copies."""
import hashlib
import os
import shutil
from PIL import Image

READ_SIZE = 1024 * 1024


class CopyCancelled(InterruptedError):
    pass


class SourceReadError(OSError):
    pass


def check_cancel(cancel):
    if cancel and cancel.is_set():
        raise CopyCancelled('Operation cancelled.')


def fingerprint(path, cancel=None, progress=None):
    digest = hashlib.sha256()
    total = 0
    with path.open('rb') as source:
        while True:
            check_cancel(cancel)
            chunk = source.read(READ_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
            if progress:
                progress(total)
    return digest.hexdigest()


def jpeg_info(path):
    """Propagate IO failures; return None only for deterministically invalid content."""
    from PIL import UnidentifiedImageError
    try:
        with Image.open(path) as image:
            if image.format != 'JPEG':
                return None
            dimensions = image.size
            image.verify()
        return dimensions
    except (UnidentifiedImageError, SyntaxError, ValueError):
        return None


def copy_and_hash(source, temporary, expected_size, cancel=None, progress=None):
    digest = hashlib.sha256()
    try:
        before = source.stat()
        dimensions = jpeg_info(source)
        if dimensions is None or before.st_size != expected_size:
            raise SourceReadError('Source changed or is no longer a valid JPEG; scan it again.')
        source_stream = source.open('rb')
    except OSError as error:
        raise SourceReadError(str(error)) from error
    total = 0
    created = False
    try:
        with source_stream, temporary.open('xb') as destination:
            created = True
            while True:
                check_cancel(cancel)
                try:
                    chunk = source_stream.read(READ_SIZE)
                except OSError as error:
                    raise SourceReadError(str(error)) from error
                if not chunk:
                    break
                destination.write(chunk)
                digest.update(chunk)
                total += len(chunk)
                if progress:
                    progress(total)
            destination.flush()
            os.fsync(destination.fileno())
        try:
            after = source.stat()
        except OSError as error:
            raise SourceReadError(str(error)) from error
        if total != expected_size or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise SourceReadError('Source changed while it was being copied.')
        try:
            shutil.copystat(source, temporary)
        except OSError:
            pass
        return digest.hexdigest(), total, dimensions
    except BaseException:
        # A real process termination is handled by the journal on the next launch.
        if created:
            temporary.unlink(missing_ok=True)
        raise
