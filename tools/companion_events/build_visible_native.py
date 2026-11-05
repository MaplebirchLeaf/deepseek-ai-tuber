"""Build only with the existing Wine toolchain, into an owner-private directory."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import stat
import subprocess


def build(toolchain, output):
    toolchain, output = Path(toolchain), Path(output)
    if not toolchain.is_absolute() or not output.is_absolute() or output.is_symlink():
        raise ValueError('absolute_owned_build_paths_required')
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = output.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError('private_output_directory_required')
    include = toolchain/'source/wine-11.0/include'
    winegcc, widl = toolchain/'runtime/bin/winegcc', toolchain/'runtime/bin/widl'
    for path in (winegcc, widl, include/'oleacc.idl', include/'wine/iaccessible2.idl'):
        if not path.is_file():
            raise ValueError('existing_wine_toolchain_required')
    # Headers come from Wine's installed source; preserve their notices. No
    # downloads, package installs, target application or native execution here.
    for name, source in (('oleacc', include/'oleacc.idl'), ('iaccessible2', include/'wine/iaccessible2.idl')):
        subprocess.run([str(widl), '-m64', '-h', '-H', str(output/f'{name}.h'), '-I', str(include), str(source)], check=True)
        (output/f'{name}.h').chmod(0o600)
    source = Path(__file__).with_name('visible_native.c')
    subprocess.run([str(winegcc), '-m64', '-O2', '-Wall', '-Wextra', '-Werror',
        '-I', str(output), '-I', str(include), '-I', str(toolchain/'build/include'),
        '-L', str(toolchain/'runtime/lib/wine/x86_64-unix'), '-o', str(output/'visible_native.exe'),
        str(source), '-loleacc', '-loleaut32', '-lole32', '-luuid'], check=True)
    receipt = {'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(), 'helper_hashes': {}}
    for name in ('visible_native.exe', 'visible_native.exe.so'):
        path = output/name
        path.chmod(0o700)
        receipt['helper_hashes'][name] = hashlib.sha256(path.read_bytes()).hexdigest()
    target = output/'build-receipt.json'
    target.write_text(json.dumps(receipt, indent=2))
    target.chmod(0o600)
    return receipt


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--toolchain', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    options = parser.parse_args()
    print(json.dumps(build(options.toolchain, options.output)))
