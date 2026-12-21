from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from enum import IntEnum

class DeviceInformationKind(IntEnum):
    ASSOCIATION_ENDPOINT = 5

class DeviceInformation:
    id: str
    name: str
    properties: Mapping[str, object]
    @staticmethod
    def find_all_async(
        selector: str, properties: Iterable[str], kind: DeviceInformationKind
    ) -> Awaitable[Sequence[DeviceInformation]]: ...
    @staticmethod
    def create_watcher(
        selector: str, properties: Iterable[str], kind: DeviceInformationKind
    ) -> DeviceWatcher: ...

class DeviceInformationUpdate:
    id: str

class DeviceWatcher:
    def add_added(self, handler: Callable[[DeviceWatcher, DeviceInformation], None]) -> object: ...
    def add_updated(
        self, handler: Callable[[DeviceWatcher, DeviceInformationUpdate], None]
    ) -> object: ...
    def add_removed(
        self, handler: Callable[[DeviceWatcher, DeviceInformationUpdate], None]
    ) -> object: ...
    def add_stopped(self, handler: Callable[[DeviceWatcher, object], None]) -> object: ...
    def start(self) -> None: ...
    def stop(self) -> None: ...
