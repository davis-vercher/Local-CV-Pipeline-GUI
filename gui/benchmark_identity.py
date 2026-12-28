r"""Optional representative benchmark. Uses only an isolated temporary library.

Run: .venv\Scripts\python.exe gui\benchmark_identity.py --images 10000
"""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
import time
from uuid import uuid4

from PIL import Image
from image_models import ImageManifest, ManagedImage
from image_store import ImageStore
from image_tracking import new_batch
from image_reconciliation import reconcile
from intake_services import ensure_intake_structure, create_class, classify_item, skip_item


def run(count):
    measurements = {'images': count}
    def measure(name, action):
        start = time.perf_counter()
        result = action()
        measurements[name] = round(time.perf_counter() - start, 3)
        print(f'{name}: {measurements[name]} seconds', flush=True)
        return result
    with tempfile.TemporaryDirectory(prefix='outdoor-identity-benchmark-') as temporary:
        folder = Path(temporary)
        root = folder / 'project'
        root.mkdir()
        unsorted, sorted_folder = ensure_intake_structure(root)
        fixture = folder / 'fixture.jpg'
        Image.new('RGB', (32, 24), (20, 40, 60)).save(fixture, 'JPEG')
        data = fixture.read_bytes()
        state = ImageManifest(str(uuid4()))
        batch = new_batch(folder, count)
        batch.update(copied=count, bytes=count * len(data), status='complete')
        state.batches.append(batch)
        digest = hashlib.sha256(data).hexdigest()
        for index in range(1, count + 1):
            name = f'IMG{index:07d}.jpg'
            (unsorted / name).write_bytes(data)
            image = ManagedImage(str(uuid4()), digest, name, f'intake/unsorted/{name}', 'unsorted',
                                 name, name, batch['batch_id'], batch['timestamp'], len(data), 32, 24)
            state.images.append(image)
            state.queue.append(image.image_id)
        state.next_filename_sequence = count + 1
        state.statistics['managed_total'] = count
        store = ImageStore(state.project_id, folder / 'app-data')
        measure('manifest_save', lambda: store.save_manifest(state))
        state = measure('manifest_load', store.load_manifest)
        measure('queue_skip', lambda: skip_item(store, state, state.items[0]))
        create_class(sorted_folder, 'Animal')
        measure('classification', lambda: classify_item(store, state, unsorted, sorted_folder, state.items[0], 'Animal'))
        callbacks = []
        result = measure('refresh', lambda: reconcile(store, root, progress=callbacks.append))
        if result.error or result.total_images != count:
            raise RuntimeError(f'Benchmark failed correctness checks: {result}')
        measurements['progress_callbacks'] = len(callbacks)
    print(json.dumps(measurements, indent=2), flush=True)
    return measurements


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--images', type=int, default=10_000)
    args = parser.parse_args()
    if not 1 <= args.images <= 50_000:
        parser.error('Use 1 to 50000 images.')
    run(args.images)
