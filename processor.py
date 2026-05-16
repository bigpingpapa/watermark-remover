import queue
from pathlib import Path

import cv2
import numpy as np
from PIL import Image


def build_mask(img_w, img_h, rect, expand=4):
    """
    rect: (x, y, w, h) in image pixel coordinates
    Returns a uint8 numpy array: 255 inside the (expanded) rect, 0 outside.
    """
    x, y, w, h = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
    x1 = max(0, x - expand)
    y1 = max(0, y - expand)
    x2 = min(img_w, x + w + expand)
    y2 = min(img_h, y + h + expand)
    mask = np.zeros((img_h, img_w), dtype=np.uint8)
    mask[y1:y2, x1:x2] = 255
    return mask


def inpaint_opencv(img_bgr, mask):
    return cv2.inpaint(img_bgr, mask, inpaintRadius=4, flags=cv2.INPAINT_TELEA)


_lama_instance = None


def _get_lama():
    global _lama_instance
    if _lama_instance is None:
        from simple_lama_inpainting import SimpleLama
        _lama_instance = SimpleLama()
    return _lama_instance


def inpaint_lama(pil_img, mask_np):
    lama = _get_lama()
    mask_pil = Image.fromarray(mask_np)
    result = lama(pil_img, mask_pil)
    return result


def process_batch(file_list, mask_rect, expand, method, output_dir, suffix, q, cancel_event, overwrite=False):
    """
    Runs in a worker thread. Puts messages on q:
      ("progress", done_count, total)
      ("file_done", output_path)
      ("error", filename, error_msg)
      ("done",)
    """
    total = len(file_list)

    for i, fpath in enumerate(file_list):
        if cancel_event.is_set():
            break

        fpath = Path(fpath)
        try:
            pil_img = Image.open(fpath).convert("RGB")
            iw, ih = pil_img.size
            mask = build_mask(iw, ih, mask_rect, expand=expand)

            if method == "lama":
                result_pil = inpaint_lama(pil_img, mask)
            else:
                img_bgr = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
                result_bgr = inpaint_opencv(img_bgr, mask)
                result_pil = Image.fromarray(cv2.cvtColor(result_bgr, cv2.COLOR_BGR2RGB))

            # Determine output path
            if overwrite:
                out_path = fpath
            elif output_dir:
                out_path = Path(output_dir) / f"{fpath.stem}{suffix}{fpath.suffix}"
            else:
                out_path = fpath.parent / f"{fpath.stem}{suffix}{fpath.suffix}"

            # Preserve JPEG quality
            if fpath.suffix.lower() in (".jpg", ".jpeg"):
                result_pil.save(out_path, quality=95, subsampling=0)
            else:
                result_pil.save(out_path)

            q.put(("file_done", str(out_path)))

        except Exception as e:
            q.put(("error", fpath.name, str(e)))

        q.put(("progress", i + 1, total))

    q.put(("done",))
