from pyrogram.raw import types as raw_types


def utf16_len(s: str) -> int:
    """Return the number of UTF-16 code units for string s."""
    if s is None:
        return 0
    return len(s.encode("utf-16-le")) // 2


def build_blockquote_entity(text: str, offset: int = 0, collapsed: bool = False):
    """Construct a raw MessageEntityBlockquote for the given text slice.

    Offset and length are measured in UTF-16 code units.
    Returns a pyrogram.raw.types.MessageEntityBlockquote instance.
    """
    length = utf16_len(text)
    flags = 0
    if collapsed:
        flags |= 1
    return raw_types.MessageEntityBlockquote(flags=flags, collapsed=collapsed, offset=offset, length=length)
