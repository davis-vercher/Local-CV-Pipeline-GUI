r"""Optional isolated browser benchmark: .venv\Scripts\python gui\benchmark_master_dataset.py"""
import argparse
import json
from pathlib import Path
import tempfile
import time
import tkinter as tk
from app_models import AppState
from app_storage import StateStore
from outdoor_vision_app import OutdoorVisionApp
from test_dataset_support import make_dataset


def run(count):
    with tempfile.TemporaryDirectory(prefix='master-dataset-benchmark-') as temporary:
        folder = Path(temporary)
        project, tracking, _ = make_dataset(folder, count)
        registry = StateStore(folder / 'app-data')
        registry.save(AppState(library_path=str(project.folder.parent), projects=[project]))
        root = tk.Tk()
        root.attributes('-alpha', 0)
        app = OutdoorVisionApp(root, registry)
        root.update()
        results = {'images': count, 'fixture': '120x80 JPEGs; isolated temporary library; Python/Tk on Windows'}
        errors = []
        root.report_callback_exception = lambda *args: errors.append(str(args[1]))
        def measure(name, work):
            start = time.perf_counter()
            work()
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                root.update()
                browser = app.dataset_ui
                if browser and not browser.worker_active:
                    time.sleep(.15)
                    root.update()
                    if not browser.worker_active:
                        break
                time.sleep(.005)
            else:
                raise RuntimeError('Benchmark timed out')
            if errors:
                raise RuntimeError(errors)
            results[name + '_seconds'] = round(time.perf_counter() - start, 3)
            print(f'{name}: {results[name + "_seconds"]} seconds', flush=True)
        try:
            app.show_project_tools(project)
            measure('summary', lambda: app._open_master_dataset(project))
            browser = app.dataset_ui
            measure('gallery_page', lambda: browser.open_class('Hog'))
            results['page_cells'] = len(browser.cells)
            results['columns'] = browser.columns
            measure('next_page', lambda: browser.show_gallery(1))
            results['cache_items'] = len(browser.cache.items)
            results['cache_payload_bytes'] = browser.cache.bytes
            measure('single_image', lambda: browser.open_image(50))
            assert browser.snapshot.total_jpegs == count
            assert results['page_cells'] == 50 and results['columns'] == 5
            assert results['cache_items'] <= 150 and results['cache_payload_bytes'] <= 64 * 1024 * 1024
        finally:
            app._dispose_intake()
            for job in root.tk.call('after', 'info'):
                root.after_cancel(job)
            root.destroy()
    print(json.dumps(results, indent=2), flush=True)
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--images', type=int, default=10_000)
    args = parser.parse_args()
    if not 51 <= args.images <= 50_000:
        parser.error('Use 51 to 50000 images.')
    run(args.images)
