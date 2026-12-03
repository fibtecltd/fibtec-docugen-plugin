"""Names that belong to the world, not to the repository being documented.

A document that says ``json``, ``FastAPI``, ``GitHub`` or ``utf-8`` is not making a claim about the source's own
identifiers, so these names are not looked up in the source (A2) and are not required in the lines a statement
cites (A1b). They are excluded AND COUNTED, never silently dropped.

This is DATA with no logic, kept as a Python module (not a text file) so that it travels with the code wherever the
package is copied: a box image, a Lambda zip or a CI checkout. Names are compared in lower case.

Contents: the standard library's top-level module names and the built-in names of Python 3.13 (frozen here, so that
the result does not depend on the interpreter that runs the scorer); HTTP, format and protocol words; the names of
common tools, services, frameworks and file formats; and the product names that look like CamelCase identifiers.
Adding a name is a change of the check, and therefore a new score version.
"""

from __future__ import annotations

_NAMES = """
ArithmeticError AssertionError AttributeError BaseException BaseExceptionGroup BlockingIOError BrokenPipeError
BufferError BytesWarning ChildProcessError ConnectionAbortedError ConnectionError ConnectionRefusedError
ConnectionResetError DeprecationWarning EOFError Ellipsis EncodingWarning EnvironmentError Exception ExceptionGroup
False FileExistsError FileNotFoundError FloatingPointError FutureWarning GeneratorExit IOError ImportError
ImportWarning IndentationError IndexError InterruptedError IsADirectoryError KeyError KeyboardInterrupt LookupError
MemoryError ModuleNotFoundError NameError None NotADirectoryError NotImplemented NotImplementedError OSError
OverflowError PendingDeprecationWarning PermissionError ProcessLookupError PythonFinalizationError RecursionError
ReferenceError ResourceWarning RuntimeError RuntimeWarning StopAsyncIteration StopIteration SyntaxError SyntaxWarning
SystemError SystemExit TabError TimeoutError True TypeError UnboundLocalError UnicodeDecodeError UnicodeEncodeError
UnicodeError UnicodeTranslateError UnicodeWarning UserWarning ValueError Warning ZeroDivisionError abc abs accept
aiohttp aiter alembic all anext angular ansible anthropic antigravity any apache api apigateway argparse array ascii
ast asyncio atexit aurora authorization awk aws axios babel bandit base64 bash basic bdb bearer bin binascii bisect
bitbucket black bool boolean bootstrap boto3 botocore breakpoint builtins bun bytearray bytes bz2 cProfile calendar
callable cargo cassandra cd cdk celery chart.js chatgpt chmod chown chr ci cidr classmethod claude claudecode cli
cloudformation cloudfront cloudwatch cmath cmd code codebuild codecs codeop codepipeline cognito collections colorsys
compile compileall complex compose composer concurrent configparser connect contextlib contextvars cookie copy copyreg
copyright cors credits crud csrf css csv ctypes curl curses cypress d3.js dataclasses datadog datetime dbm decimal
delattr delete deno dict difflib dir dis divmod django dns docker dockerfile doctest docugen dynamodb ec2 ecr ecs eks
elasticache elasticsearch email encodings ensurepip enum enumerate errno esbuild eslint etag eval eventbridge exec
exit express express.js false fargate fastapi faulthandler fcntl filecmp fileinput filter flake8 flask float fnmatch
format fractions frozenset ftp ftplib functools genericpath get getattr getopt getpass gettext gin git github
github.com gitlab glob globals golang gradle grafana graphlib graphql grep grp grpc gui guid gunicorn gzip hasattr
hash hashlib head heapq helm help hex hibernate hmac host html http https httpx iam ide idlelib imaplib importlib ini
input inspect int integer intellij ios ipaddress ipv4 ipv6 isinstance isort issubclass iter itertools jackson
javascript jest jinja jinja2 jq jquery json jsonl junit jwt kafka keyword kms kubectl kubernetes lambda laravel len
license linecache list locale locals lodash logging lombok lzma macos mailbox make map mariadb markdown marshal math
maven max memoryview mermaid mimetypes min mkdocs mmap mocha mockito modulefinder mongodb msvcrt multiprocessing mypy
mysql nan netrc next next.js nextjs nginx node node.js nodejs none nox npm npx ntpath nturl2path null numba number
numbers numpy nuxt oauth oauth2 object oct oidc opcode open openai openapi opensearch operator options optparse ord
origin orm pandas patch pathlib pdb pickle pickletools pip pipx pkgutil plantuml platform playwright plistlib pnpm
polars poplib posix posixpath post postgres postgresql pow powershell pprint prettier print profile prometheus
property protobuf pstats pty pulumi put pwd py_compile pyarrow pyclbr pydantic pydoc pydoc_data pyexpat pygments
pylint pypi pyright pytest python python3 queue quit quopri rabbitmq rails random range rds react react.js readline
redis referer repr reprlib requests resource rest reversed rlcompleter rollup round route53 rspec ruff runpy rustc s3
saml sched scipy sdk secrets secretsmanager sed select selectors sentry serde set setattr sftp shelve shlex shutil
signal site slice smtp smtplib sns socket socketserver sorted sphinx spring springboot sql sqlalchemy sqlite sqlite3
sqs sre_compile sre_constants sre_parse ssh ssl starlette stat staticmethod statistics stepfunctions str string
stringprep stripe struct subprocess sudo sum super svelte swagger symfony symtable sys sysconfig syslog tabnanny
tailwind tar tarfile tcp tempfile termios terraform textwrap this threading three.js time timeit tkinter tls token
tokenize tokio toml tomllib tox trace traceback tracemalloc true tsc tsv tsx tty tuple turtle turtledemo type types
typescript typing udp ui undefined unicodedata unittest unzip uri url urllib urllib3 urn utf uuid uvicorn ux vagrant
vars vary venv virtualenv vite vitest vpc vscode vue vue.js warnings wave weakref webbrowser webpack wget winreg
winsound wsgiref xml xmlrpc xss yaml yarn yml zip zipapp zipfile zipimport zlib zoneinfo zsh
"""

EXTERNAL_NAMES: frozenset[str] = frozenset(n.lower() for n in _NAMES.split())


def is_external(value: str) -> bool:
    """True if ``value`` (an identifier or a file name) is a name from outside the repository."""
    return value.lower() in EXTERNAL_NAMES
