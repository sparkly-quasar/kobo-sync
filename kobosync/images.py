"""Covers sized for whoever asks: the Kobo wants a JPEG of a given size."""
import io

from . import epub

try:
    from PIL import Image
except ImportError:      # covers are then served as they are in the book
    Image = None


def cover_jpeg(path, width=None, height=None, greyscale=False):
    """(bytes, mime) of the book's cover, fitted inside width x height, or None."""
    found = epub.cover(path)
    if not found:
        return None
    data, mime = found
    if Image is None:
        return data, mime
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        img = img.convert("L" if greyscale else "RGB")
        if width and height and (img.width > width or img.height > height):
            img.thumbnail((width, height))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=85)
        return out.getvalue(), "image/jpeg"
    except Exception:        # a cover Pillow can't read is still a cover
        return data, mime
