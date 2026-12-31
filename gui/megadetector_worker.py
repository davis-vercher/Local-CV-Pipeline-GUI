"""Isolated CUDA-only worker. Only the JSON protocol goes to stdout."""

import hashlib
import json
import sys
from io import BytesIO
from pathlib import Path

output = sys.stdout
sys.stdout = sys.stderr


def reply(**values):
    print(json.dumps(dict(version=1, **values), allow_nan=False), file=output, flush=True)


def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise PermissionError("Detector runs offline")


def main():
    sys.addaudithook(offline)
    weights = Path(sys.argv[1])
    if not weights.is_file() or hashlib.sha256(weights.read_bytes()).hexdigest() != sys.argv[2]:
        raise RuntimeError("Missing or invalid weights. Run detector setup again.")
    import torch
    from megadetector.detection import pytorch_detector as md
    from PIL import Image, ImageOps

    if not torch.version.cuda:
        raise RuntimeError("CUDA runtime missing. Reinstall detector.")
    if not torch.cuda.is_available():
        raise RuntimeError(
            "No compatible NVIDIA GPU detected. Auto Annotate requires CUDA. "
            "Check your NVIDIA driver and run setup diagnostics again."
        )
    # Preserve precision through the package's JSON formatting step.
    md.CONF_DIGITS = md.COORD_DIGITS = 16
    detector = md.PTDetector(str(weights), detector_options={"device": "cuda:0", "model_type": "yolov5"})
    if not next(detector.model.parameters()).is_cuda:
        raise RuntimeError("Model did not load on CUDA.")
    categories = {"1": "animal", "2": "person", "3": "vehicle"}

    @torch.inference_mode()
    def infer(image, threshold):
        result = detector.generate_detections_one_image(image, detection_threshold=threshold - 0.000001)
        torch.cuda.synchronize()
        if result.get("failure"):
            raise RuntimeError(
                "GPU inference failed. Check GPU memory and driver. " + str(result["failure"])
            )
        return [[categories[str(d["category"])], d["conf"], *d["bbox"]] for d in result["detections"]]

    infer(Image.new("RGB", (320, 240)), 0.2)
    device = torch.cuda.get_device_name(0)
    reply(device=device, model=sys.argv[2], cuda=torch.version.cuda)
    while True:
        line = sys.stdin.buffer.readline(65537)
        if not line:
            return
        if len(line) > 65536:
            raise ValueError("Request too large")
        req = json.loads(line)
        if req["version"] != 1:
            raise ValueError("Unknown protocol")
        ids = dict(ids=req["ids"], model=sys.argv[2], device=device)
        try:
            data = Path(req["path"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != req["sha"]:
                raise ValueError("Fingerprint mismatch")
            with Image.open(BytesIO(data)) as src:
                if src.format != "JPEG":
                    raise ValueError("Expected a JPEG")
                orientation = src.getexif().get(274, 1)
                if type(orientation) != int or not 1 <= orientation <= 8:
                    orientation = 1
                image = ImageOps.exif_transpose(src).convert("RGB")
                dims = [*src.size, orientation, *image.size]
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            reply(**ids, error=str(exc))
            continue
        with image:
            detections = infer(image, req["threshold"])
        reply(**ids, dimensions=dims, detections=detections, peak=torch.cuda.max_memory_allocated())


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        reply(fatal=str(exc))
        raise
