# hoplon_core/images.py: images you attach (a handler: it reads the image files you name).
#
# PNG and JPEG only, known by their first bytes, sent exactly as the file is: what goes is your decision. Only the
# header is read, for the size in pixels; nothing is decoded or changed.
#
# Uses: base

class ImageError(ValueError):
    pass


JPEG_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def image_kind(data):
    """"png" or "jpeg" from the first bytes, or None. The name of the file plays no part."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    return None


def image_size(data):
    """(kind, width, height) from the image's header, for the limit and the context estimate. Nothing is decoded and
    nothing is changed: the file goes as it is. Raises ImageError for anything else."""
    kind = image_kind(data)
    if kind == "png":
        if len(data) < 24 or data[12:16] != b"IHDR":
            raise ImageError("a PNG must start with its header chunk")
        w, h = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    elif kind == "jpeg":
        w, h = _jpeg_size(data)
    else:
        raise ImageError("not a PNG or JPEG image (by its first bytes)")
    if not (0 < w <= IMAGE_SIDE_MAX and 0 < h <= IMAGE_SIDE_MAX):
        raise ImageError(f"it says it is {w}x{h} pixels; hoplon takes up to {IMAGE_SIDE_MAX} on a side")
    return kind, w, h


def _jpeg_size(data):
    pos, n = 2, len(data)
    while pos + 4 <= n and data[pos] == 0xFF:
        m = data[pos + 1]
        if m == 0xFF:                       # a fill byte
            pos += 1
            continue
        if 0xD0 <= m <= 0xD9 or m == 0x01:  # markers without a length
            pos += 2
            continue
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if m in JPEG_SOF and length >= 7 and pos + 9 <= n:
            return int.from_bytes(data[pos + 7:pos + 9], "big"), int.from_bytes(data[pos + 5:pos + 7], "big")
        if m == 0xDA or length < 2:
            break
        pos += 2 + length
    raise ImageError("the JPEG has no frame header where it should, so its size is unknown")


def image_tokens(w, h):
    """An estimate of what an image costs in context, as OpenAI counts a detailed one: scaled to fit 2048x2048,
    then its short side to 768, then 170 for each 512-pixel tile and 85 besides. Other servers differ."""
    scale = min(1.0, 2048 / max(w, h))
    w, h = w * scale, h * scale
    scale = min(1.0, 768 / min(w, h))
    w, h = w * scale, h * scale
    return 85 + 170 * math.ceil(w / 512) * math.ceil(h / 512)


def read_image(path):
    """Read an image file you named: a regular file (never a FIFO or a device), at most IMAGE_CAP bytes. Raises
    ImageError."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as e:
        raise ImageError(f"cannot read it: {e.strerror}")
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):        # looked at before fdopen, which refuses a folder with an error of its own
        os.close(fd)
        raise ImageError("not a regular file")
    with os.fdopen(fd, "rb") as f:
        if st.st_size > IMAGE_CAP:
            raise ImageError(f"it is {st.st_size} bytes; hoplon takes images up to {IMAGE_CAP} "
                             "(it can't shrink one: save a smaller copy)")
        data = f.read(IMAGE_CAP + 1)
    if len(data) > IMAGE_CAP:
        raise ImageError(f"it is over {IMAGE_CAP} bytes")
    return data


def is_image_file(path):
    """Does the file start like an image hoplon takes? Anything unreadable is left to the text path's errors."""
    try:
        with open(os.path.expanduser(path), "rb") as f:
            return image_kind(f.read(8)) is not None
    except OSError:
        return False


def load_image(path):
    """An image file you named, as a conversation keeps it: its bytes as they are. Raises ImageError."""
    data = read_image(path)
    kind, w, h = image_size(data)
    return {"label": f"image {os.path.basename(path)}", "kind": kind, "width": w, "height": h, "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "tokens": image_tokens(w, h), "data": base64.b64encode(data).decode("ascii")}
