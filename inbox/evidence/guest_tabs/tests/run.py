import ctypes as c
import json, os, platform, socket, sys, threading
from pathlib import Path

print(platform.platform(), sys.version, flush=True)
assert [name for _, name in socket.if_nameindex()] == ['lo']
assert all(os.statvfs(p).f_flag & os.ST_RDONLY for p in ['/src', '/tests'])
print('network', socket.if_nameindex(), 'readonly /src /tests', 'env keys', sorted(os.environ))
j = c.CDLL('libjavascriptcoregtk-4.1.so.0')
print('JavaScriptCoreGTK', *(getattr(j, 'jsc_get_' + key + '_version')()
                             for key in ['major', 'minor', 'micro']))
P = c.c_void_p
j.jsc_context_new.restype = P
j.jsc_context_evaluate.argtypes = [P, c.c_char_p, c.c_ssize_t]
j.jsc_context_evaluate.restype = P
j.jsc_value_to_string.argtypes = [P]
j.jsc_value_to_string.restype = c.c_char_p
j.jsc_context_get_exception.argtypes = [P]
j.jsc_context_get_exception.restype = P
j.jsc_exception_report.argtypes = [P]
j.jsc_exception_report.restype = c.c_char_p
passed = False

def run():
    global passed
    ctx = j.jsc_context_new()
    def evaluate(src):
        val = j.jsc_context_evaluate(ctx, src.encode(), -1)
        err = j.jsc_context_get_exception(ctx)
        if err:
            raise RuntimeError(j.jsc_exception_report(err).decode())
        return j.jsc_value_to_string(val).decode()
    product = '\n'.join(Path('/src', f).read_text() for f in ['guest_live.js', 'guest_suggest.js', 'guest.js'])
    evaluate('const product = ' + json.dumps(product) + ';\n' + Path('/tests/guest_tabs.js').read_text())
    print(evaluate('logs.join("\\n")'))
    passed = evaluate('finished && failures === 0') == 'true'

# Worker stack bounds are available without mounting procfs.
thread = threading.Thread(target=run)
thread.start()
thread.join()
sys.exit(0 if passed else 1)
