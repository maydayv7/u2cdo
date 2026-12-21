from typing import NotRequired, TypedDict

class Interface(TypedDict):
    vendor_id: int
    product_id: int
    path: bytes
    bus_type: NotRequired[int]
    usage_page: NotRequired[int]
    usage: NotRequired[int]
    manufacturer_string: NotRequired[str | None]
    product_string: NotRequired[str | None]

class device:
    def open_path(self, path: bytes) -> None: ...
    def set_nonblocking(self, value: int) -> int: ...
    def write(self, data: bytes) -> int: ...
    def read(self, size: int, timeout_ms: int = ...) -> list[int]: ...
    def close(self) -> None: ...

def enumerate(vid: int, pid: int) -> list[Interface]: ...
