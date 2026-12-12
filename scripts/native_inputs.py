"""PE inspection helpers from AuroraView Unreal (see legacy/ue418/LICENSE-AuroraView)."""

import hashlib
import struct


class BuildError(RuntimeError):
    """A trusted native build input is missing or incompatible."""


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def validate_win64_dll(path):
    """Reject empty, renamed, non-PE, non-x64, and executable-only outputs."""
    try:
        with path.open('rb') as stream:
            header = stream.read(64)
            if len(header) < 64 or header[:2] != b'MZ':
                raise BuildError(f'Not a Windows PE DLL: {path}')
            pe_offset = struct.unpack_from('<I', header, 60)[0]
            if pe_offset < 64:
                raise BuildError(f'Invalid PE header offset: {path}')
            stream.seek(pe_offset)
            pe = stream.read(24)
            if len(pe) != 24 or pe[:4] != b'PE\0\0':
                raise BuildError(f'Invalid Windows PE signature: {path}')
            machine, sections = struct.unpack_from('<HH', pe, 4)
            optional_size, characteristics = struct.unpack_from('<HH', pe, 20)
            optional = stream.read(optional_size)
            if (machine != 0x8664 or not sections or not characteristics & 0x2000 or
                    optional_size < 112 or len(optional) != optional_size or
                    struct.unpack_from('<H', optional)[0] != 0x20B):
                raise BuildError(f'Output is not a Win64 DLL: {path}')
            section_headers = stream.read(40 * sections)
            if len(section_headers) != 40 * sections:
                raise BuildError(f'Truncated PE sections: {path}')
            file_size = path.stat().st_size
            for offset in range(0, len(section_headers), 40):
                raw_size, raw_pointer = struct.unpack_from('<II', section_headers, offset + 16)
                if raw_size and (not raw_pointer or raw_pointer + raw_size > file_size):
                    raise BuildError(f'Truncated PE section data: {path}')
    except OSError as error:
        raise BuildError(f'Required native DLL is absent: {path}') from error
