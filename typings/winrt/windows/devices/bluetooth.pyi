from enum import IntEnum

class BluetoothConnectionStatus(IntEnum):
    DISCONNECTED = 0
    CONNECTED = 1

class BluetoothLEDevice:
    @staticmethod
    def get_device_selector_from_connection_status(status: BluetoothConnectionStatus) -> str: ...
