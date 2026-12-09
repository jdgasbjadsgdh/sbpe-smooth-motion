"""Load the single-file plugin outside the game: SBPE's _remote, manager and
util are stubbed (or given), then restored, so each test gets its own copy."""
import importlib.util
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
FILE = os.path.join(HERE, '..', 'smooth_motion.py')
# A folder holding builds/windows-client/{sbpe,game/mvmmoclient.exe,from-vm/...zip};
# or set SM_SBPE_DIR, SM_SBPE_ZIP and SM_WINDOWS_EXE. Suites that need a file skip without it.
CHECKOUT = os.environ.get('SM_CHECKOUT', os.path.join(HERE, 'local'))
# Windows SBPE folders: the BarSteak checkout's (its manager calls onUnload) and
# the stock 1.7.0 zip (its manager does not).
SBPE_DIR = os.environ.get('SM_SBPE_DIR', os.path.join(CHECKOUT, 'builds/windows-client/sbpe'))
STOCK_ZIP = os.environ.get('SM_SBPE_ZIP', os.path.join(CHECKOUT, 'builds/windows-client/from-vm/sbpe-1-sbpe-windows-1.7.0.zip'))
STOCK_MANAGER = 'loading-probe-backups\\20261024-110002-550739\\manager.py'  # the untouched 1.7.0 copy
EXE = os.environ.get('SM_WINDOWS_EXE', os.path.join(CHECKOUT, 'builds/windows-client/game/mvmmoclient.exe'))


class PluginBase:
    def __init__(self, refs, config):
        self.refs, self.config = refs, config


def load(remote=None, manager=None, util=None, name='plugin_smooth_motion'):
    stubs = {'_remote': remote or types.SimpleNamespace(ffi=None, lib=None),
             'manager': manager or types.SimpleNamespace(PluginBase=PluginBase),
             'util': util or types.SimpleNamespace(PlainText=object)}
    saved = {key: sys.modules.get(key) for key in stubs}
    sys.modules.update(stubs)
    try:
        spec = importlib.util.spec_from_file_location(name, FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        for key, value in saved.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value
    return module


def manager_module(source=None, label='manager'):
    """SBPE's manager.py as a module: the checkout's (patched) by default, or
    the given source text (the stock zip's)."""
    if source is None:
        spec = importlib.util.spec_from_file_location(label, os.path.join(SBPE_DIR, 'manager.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    module = types.ModuleType(label)
    exec(compile(source, label + '.py', 'exec'), module.__dict__)
    return module


def stock_manager_source():
    import zipfile
    with zipfile.ZipFile(STOCK_ZIP) as z:
        return z.read(STOCK_MANAGER).decode('utf-8')


_shared = None


def shared():
    global _shared
    if _shared is None:
        _shared = load()
    return _shared
