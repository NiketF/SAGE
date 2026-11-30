import ctypes
from ctypes import wintypes
import struct
import unittest

from sage.platform.windows.mft import FSCTL_GET_NTFS_FILE_RECORD, _ntfs_file_records


class NtfsFileRecordTests(unittest.TestCase):
    def test_descends_from_returned_ordinal_and_keeps_record_order(self):
        calls = []
        test = self

        class Kernel:
            def DeviceIoControl(self, handle, control, data, size, output, capacity, received, overlapped):
                test.assertEqual(control, FSCTL_GET_NTFS_FILE_RECORD)
                requested = ctypes.cast(data, ctypes.POINTER(ctypes.c_uint64)).contents.value
                calls.append(requested)
                ordinal = {8: 6, 5: 2, 1: 0}[requested]
                struct.pack_into('<QI', output, 0, (7 << 48) | ordinal, 1024)
                output[12:16] = b'FILE'
                ctypes.cast(received, ctypes.POINTER(wintypes.DWORD)).contents.value = 1036
                return True

        records = list(_ntfs_file_records(Kernel(), 1, 1024, 9 * 1024, None))
        self.assertEqual(calls, [8, 5, 1])
        self.assertEqual([ordinal for ordinal, _ in records], [6, 2, 0])
        self.assertTrue(all(record[:4] == b'FILE' and len(record) == 1024 for _, record in records))


if __name__ == '__main__':
    unittest.main()
