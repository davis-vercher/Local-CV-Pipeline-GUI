"""Isolated synthetic managed datasets for browser tests/benchmarks only."""
import hashlib
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from PIL import Image
from app_models import ProjectRecord
from image_models import ImageManifest, ManagedImage
from image_store import ImageStore
from image_tracking import new_batch


def make_dataset(folder, count=3):
    folder = Path(folder)
    root = folder / 'library' / 'Project'
    for name in ('Hog', 'Deer'):
        (root / 'intake' / 'sorted' / name).mkdir(parents=True)
    (root / 'intake' / 'unsorted').mkdir()
    buffer = BytesIO()
    with Image.new('RGB', (120, 80), (30, 90, 120)) as image:
        image.save(buffer, 'JPEG')
    data = buffer.getvalue()
    project = ProjectRecord(name='Project', path=str(root))
    state = ImageManifest(project.project_id)
    batch = new_batch(folder / 'source', count)
    batch.update(status='complete', copied=count, bytes=count * len(data))
    state.batches.append(batch)
    digest = hashlib.sha256(data).hexdigest()
    for index in range(1, count + 1):
        name = f'IMG{index:07d}.jpg'
        relative = f'intake/sorted/Hog/{name}'
        (root / relative).write_bytes(data)
        state.images.append(ManagedImage(str(uuid4()), digest, name, relative, 'sorted', name, name,
                                        batch['batch_id'], batch['timestamp'], len(data), 120, 80))
    state.next_filename_sequence = count + 1
    state.statistics['managed_total'] = count
    store = ImageStore(project.project_id, folder / 'app-data')
    store.save_manifest(state)
    return project, store, data
