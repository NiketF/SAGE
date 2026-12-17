"""Native Windows adapters used by SAGE."""


def lower_current_thread_priority() -> None:
    """Let foreground input win when a background Windows worker is CPU-bound."""
    import os

    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    try:
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetCurrentThread.restype = wintypes.HANDLE
        kernel.SetThreadPriority.argtypes = (wintypes.HANDLE, ctypes.c_int)
        kernel.SetThreadPriority.restype = wintypes.BOOL
        kernel.SetThreadPriority(kernel.GetCurrentThread(), -1)  # THREAD_PRIORITY_BELOW_NORMAL
    except (OSError, AttributeError):
        pass
