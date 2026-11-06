"""Build only with the existing Wine toolchain, into an owner-private directory."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import stat
import subprocess

SIMPLEDOM_IDL_SHA256 = '51db32e5706e9780c0a29458ec689c615c87dd590ba74ab275f9cb5fb8cc5acc'


def simpledom_prefix(prefix):
    """This dependency belongs to one existing dedicated Wine prefix only."""
    prefix = Path(prefix)
    if (not prefix.is_absolute() or prefix.resolve() != prefix
            or prefix == Path.home()/'.wine' or not (prefix/'system.reg').is_file()
            or not (prefix/'drive_c').is_dir() or prefix.stat().st_uid != os.getuid()
            or stat.S_IMODE(prefix.stat().st_mode) != 0o700):
        raise ValueError('owned_dedicated_wine_prefix_required')
    return prefix


def build_simpledom(toolchain, output, prefix):
    """Build the pinned standard COM proxy; do not install or run anything."""
    include = toolchain/'source/wine-11.0/include'
    widl, winegcc = toolchain/'runtime/bin/widl', toolchain/'runtime/bin/winegcc'
    source = Path(__file__).with_name('vendor')/'isimpledom/ISimpleDOMNode.idl'
    if hashlib.sha256(source.read_bytes()).hexdigest() != SIMPLEDOM_IDL_SHA256:
        raise ValueError('simpledom_source_changed')
    subprocess.run([str(widl), '-m64', '-Oif', '-p', '-h', '-u', '-I', str(include), str(source)], cwd=output, check=True)
    subprocess.run([str(widl), '--dlldata-only', 'ISimpleDOMNode'], cwd=output, check=True)
    spec = output/'visible_dom_proxy.spec'
    spec.write_text('@ stdcall DllGetClassObject(ptr ptr ptr)\n@ stdcall DllCanUnloadNow()\n')
    flags = ['-m64', '-O2', '-Wall', '-Wextra', '-Werror', '-I', str(output),
             '-I', str(include), '-I', str(toolchain/'build/include'),
             '-L', str(toolchain/'runtime/lib/wine/x86_64-unix')]
    subprocess.run([str(winegcc), *flags, '-shared', '-o', str(output/'visible_dom_proxy.dll'),
        str(spec), str(output/'ISimpleDOMNode_p.c'), str(output/'ISimpleDOMNode_i.c'), str(output/'dlldata.c'),
        '-loleaut32', '-lole32', '-lrpcrt4', '-luuid'], check=True)
    proxy = output/'visible_dom_proxy.dll.so'
    proxy_hash = hashlib.sha256(proxy.read_bytes()).hexdigest()
    windows_path = 'Z:' + str(proxy).replace('/', '\\')
    if len(windows_path.encode('utf-16-le'))//2>=512:
        raise ValueError('simpledom_proxy_path_too_long')
    expected = output/'simpledom_expected.h'
    expected.write_text('#define EXPECTED_PREFIX '+json.dumps(str(prefix), ensure_ascii=False)+'\n'
        '#define EXPECTED_PROXY_DLL u'+json.dumps(windows_path, ensure_ascii=False)+'\n'
        '#define EXPECTED_OWNER_MARKER u"simpledom-v1:'+proxy_hash+'"\n')
    registry = Path(__file__).with_name('simpledom_registry.c')
    subprocess.run([str(winegcc), *flags, '-o', str(output/'simpledom_registry.exe'), str(registry), '-ladvapi32'], check=True)
    artifacts = ('visible_dom_proxy.dll.so', 'simpledom_registry.exe', 'simpledom_registry.exe.so')
    for path in output.iterdir():
        if path.is_file() and path.name not in ('visible_native.exe', 'visible_native.exe.so'):
            path.chmod(0o700 if path.name in artifacts else 0o600)
    return {'schema':1, 'proxy_path':str(proxy), 'proxy_sha256':proxy_hash,
        'registry_helper_path':str(output/'simpledom_registry.exe'),
        'registry_helper_sha256':hashlib.sha256((output/'simpledom_registry.exe').read_bytes()).hexdigest(),
        'registry_helper_so_sha256':hashlib.sha256((output/'simpledom_registry.exe.so').read_bytes()).hexdigest()}


def build(toolchain, output, *, with_simpledom=False, prefix=None):
    toolchain, output = Path(toolchain), Path(output)
    if not toolchain.is_absolute() or not output.is_absolute() or output.is_symlink():
        raise ValueError('absolute_owned_build_paths_required')
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = output.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError('private_output_directory_required')
    if with_simpledom:
        if prefix is None:
            raise ValueError('simpledom_prefix_required')
        prefix = simpledom_prefix(prefix)
        # Preserve the old uninstaller and its exact DLL/owner marker. A new
        # dependency build gets a fresh directory rather than overwriting it.
        if output.resolve()!=output or any(output.iterdir()):
            raise ValueError('fresh_simpledom_build_directory_required')
    elif prefix is not None:
        raise ValueError('simpledom_flag_required')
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
    receipt = {'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
               'source_headers': {'visible_viewer_uid.h': hashlib.sha256(
                   source.with_name('visible_viewer_uid.h').read_bytes()).hexdigest()},
               'helper_hashes': {}}
    for name in ('visible_native.exe', 'visible_native.exe.so'):
        path = output/name
        path.chmod(0o700)
        receipt['helper_hashes'][name] = hashlib.sha256(path.read_bytes()).hexdigest()
    if with_simpledom:
        receipt['simpledom_compat'] = build_simpledom(toolchain, output, prefix)
        receipt['simpledom_sources'] = {'idl_sha256':SIMPLEDOM_IDL_SHA256,
            'registry_sha256':hashlib.sha256(source.with_name('simpledom_registry.c').read_bytes()).hexdigest()}
    target = output/'build-receipt.json'
    target.write_text(json.dumps(receipt, indent=2))
    target.chmod(0o600)
    return receipt


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--toolchain', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--with-simpledom', action='store_true', help='Build the optional per-prefix standard COM dependency without installing it')
    parser.add_argument('--prefix', type=Path, help='Existing dedicated owner-private Companion Wine prefix')
    options = parser.parse_args()
    print(json.dumps(build(options.toolchain, options.output, with_simpledom=options.with_simpledom, prefix=options.prefix)))
