"""Private stdio MCP tools for Hippo's Codex worker. Never a general shell."""
import fnmatch
import json
import os
from pathlib import Path
import subprocess
import sys

from hippo import commands
from hippo.agent import SECRET_DIRS, SECRET_PATTERNS, check_bash
from hippo.fsutil import atomic_write_text


class Tools:
    def __init__(self, policy):
        self.policy = policy
        self.cwd = Path(policy['cwd']).resolve()
        self.roots = [self.cwd, *(Path(p).resolve() for p in policy['read_roots'])]
        self.count = 0

    def path(self, value, write=False):
        p = Path(value)
        p = p if p.is_absolute() else self.cwd / p
        if any(part.is_symlink() for part in [p, *p.parents]):
            raise ValueError('symlink paths are not permitted')
        p = p.resolve()
        if not any(p.is_relative_to(root) for root in self.roots):
            raise ValueError('path is outside this run')
        if any(part in SECRET_DIRS or part in ('.git', '.codex', '.claude', '.agents')
               or any(fnmatch.fnmatchcase(part, pat) for pat in SECRET_PATTERNS) for part in p.parts):
            raise ValueError('private file is not readable')
        if write:
            def matches(rule):
                if not rule.startswith(('Edit(', 'Write(')):
                    return False
                pattern = rule.split('(', 1)[1][:-1]
                if pattern.startswith('//'):
                    pattern = pattern[1:]
                return fnmatch.fnmatchcase(str(p), pattern)
            if (not p.is_relative_to(self.cwd) or not any(map(matches, self.policy['allow']))
                    or any(map(matches, self.policy['deny']))):
                raise ValueError('file is not writable in this stage; use a Hippo command for structured memory')
        return p

    def call(self, args):
        self.count += 1
        atomic_write_text(Path(self.policy['receipt']), json.dumps({'tool_calls': self.count}))
        if self.count > self.policy['max_tool_calls']:
            raise ValueError('Hippo tool-call limit exceeded; finish now')
        action = args['action']
        if action == 'command':
            command = args['command']
            reason = check_bash(command, self.policy['prefixes'])
            if reason:
                raise ValueError(reason)
            result = subprocess.run(commands.literal_argv(command), cwd=self.cwd,
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
            if result.returncode:
                raise ValueError((result.stderr or result.stdout)[-20000:])
            return result.stdout[-20000:]
        path = self.path(args.get('path', '.'), write=action == 'write')
        if action == 'read':
            with path.open() as f:
                text = f.read(1000000)
            start = max(0, int(args.get('offset', 0)))
            return text[start:start + 30000]
        if action == 'write':
            content = args['content']
            if len(content) > 1000000:
                raise ValueError('document too large')
            atomic_write_text(path, content)
            return 'saved ' + str(path)
        if action in ('list', 'search'):
            found = []
            for base, dirs, files in os.walk(path):
                dirs[:] = [d for d in dirs if self._readable(Path(base) / d)]
                for name in files:
                    p = Path(base) / name
                    if not self._readable(p):
                        continue
                    if action == 'list':
                        found.append(str(p))
                    else:
                        try:
                            with p.open() as f:
                                body = f.read(1000000)
                            for n, line in enumerate(body.splitlines(), 1):
                                if args.get('query', '') in line:
                                    found.append(f'{p}:{n}:{line[:300]}')
                        except (OSError, UnicodeError):
                            continue
                    if len(found) >= 300:
                        return '\n'.join(found[:300]) + '\n(truncated; narrow the path/query)'
            return '\n'.join(found)
        raise ValueError('unknown action')

    def _readable(self, p):
        try:
            self.path(str(p))
            return True
        except ValueError:
            return False


def main():
    tools = Tools(json.loads(Path(sys.argv[1]).read_text()))
    schema = {'type': 'object', 'properties': {
        'action': {'type': 'string', 'enum': ['read', 'list', 'search', 'write', 'command']},
        **{k: {'type': 'string'} for k in ('path', 'query', 'content', 'command')},
        'offset': {'type': 'integer'}}, 'required': ['action']}
    for line in sys.stdin:
        request = json.loads(line)
        if 'id' not in request:
            continue
        try:
            method = request['method']
            if method == 'initialize':
                result = {'protocolVersion': request['params']['protocolVersion'],
                          'capabilities': {'tools': {}}, 'serverInfo': {'name': 'hippo-worker', 'version': '1.0'}}
            elif method == 'tools/list':
                result = {'tools': [{'name': 'memory', 'description': 'Read/list/search approved files, write approved prose or drafts, or run one allowed Hippo command. Paths may be absolute. Search is literal. Read offset is characters.', 'inputSchema': schema}]}
            elif method == 'tools/call':
                try:
                    if request['params']['name'] != 'memory':
                        raise ValueError('unknown tool')
                    text = tools.call(request['params']['arguments'])
                    result = {'content': [{'type': 'text', 'text': text}]}
                except Exception as e:
                    result = {'isError': True, 'content': [{'type': 'text', 'text': str(e)}]}
            elif method == 'ping':
                result = {}
            else:
                raise ValueError('unsupported method')
            response = {'jsonrpc': '2.0', 'id': request['id'], 'result': result}
        except Exception as e:
            response = {'jsonrpc': '2.0', 'id': request['id'], 'error': {'code': -32601, 'message': str(e)}}
        print(json.dumps(response), flush=True)


if __name__ == '__main__':
    main()
