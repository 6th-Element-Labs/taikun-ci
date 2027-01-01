"""Bounded, read-only lexical discovery in pinned Git objects."""
from collections import Counter, defaultdict
import re
import subprocess
from pathlib import PurePosixPath

from .selector import git

# Discovery is an aid, not a proof of dependencies. Keep its input and output bounded.
WORDS = re.compile(r'[A-Za-z_][A-Za-z0-9_]{2,}')
CAMEL = re.compile(r'[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)|[0-9]+')
STOP = set('const return await export import function string boolean number undefined async true false test this from with then else type null error throw new class select value values name data result request response actor context input output readonly private public'.split())
SOURCE_SUFFIXES = ('.ts', '.tsx', '.js', '.mjs', '.py', '.go', '.rs', '.sql', '.java')


def terms(text):
    result = set()
    for word in WORDS.findall(text):
        parts = CAMEL.findall(word.replace('_', ' '))
        for term in [word.lower(), *(p.lower() for p in parts)]:
            if len(term) >= 3 and term not in STOP:
                result.add(term)
    return result


def changed_text(patches):
    return '\n'.join(line[1:] for patch in patches.values() for line in patch.splitlines()
                     if line.startswith(('+', '-')) and not line.startswith(('+++', '---')))


def excerpts(lines, index, radius):
    return max(1, index - radius), min(len(lines), index + radius)


def discover(directory, base, head, rule_files, patches):
    # Full approved documents are read locally; selected lines are sent with original numbers.
    change = changed_text(patches)
    keywords = terms(change)
    for path in patches:
        keywords.update(terms(PurePosixPath(path).stem))
    selected_rules = []
    selected_source = []
    for path in rule_files:
        # An explicit excerpt stays as requested.
        if re.fullmatch(r'(.+):[1-9][0-9]*-[1-9][0-9]*', path):
            selected_rules.append(path)
            continue
        lines = git(directory, 'show', f'{base}:{path}').decode().splitlines()
        if not lines:
            continue
        scores = [(len(terms(line) & keywords), i) for i, line in enumerate(lines, 1) if line.strip()]
        ranks = sorted((score, i) for score, i in scores if score > 0)
        windows = []
        for score, i in reversed(ranks):
            first, last = excerpts(lines, i, 2)
            if any(first <= end and last >= start for start, end in windows):
                continue
            windows.append((first, last))
            if len(windows) == 3:
                break
        selected_rules.extend(f'{path}:{first}-{last}' for first, last in sorted(windows))
    # Search for exact changed identifiers, not arbitrary model-generated regexes.
    counts = Counter(WORDS.findall(change))
    identifiers = sorted((word for word in counts if len(word) >= 7 and word.lower() not in STOP),
                         key=lambda word: (-counts[word], -len(word), word))[:8]
    paths = [p.decode() for p in git(directory, 'ls-tree', '-r', '--name-only', '-z', head).split(b'\0') if p]
    candidates = {path for path in paths if path.endswith(SOURCE_SUFFIXES) and not path.startswith(('tests/', 'test/', 'spec/'))}
    # Bound discovery to repository source and prefer exact symbol matches near changed files.
    if identifiers and candidates:
        hits = defaultdict(list)
        args = ['git', '-C', str(directory), 'grep', '-n', '-I', '-F', '-m', '2']
        for word in identifiers:
            args.extend(['-e', word])
        args.extend([head, '--', *['*' + suffix for suffix in SOURCE_SUFFIXES]])
        result = subprocess.run(args, capture_output=True, timeout=20)
        if result.returncode not in (0, 1):
            raise RuntimeError('Pinned source discovery failed')
        if len(result.stdout) <= 500_000:
            for entry in result.stdout.decode('utf-8', errors='replace').splitlines():
                # Git grep against a tree returns SHA:path:line:text.
                parts = entry.split(':', 3)
                if len(parts) != 4 or parts[1] not in candidates or not parts[2].isdigit():
                    continue
                path, line, text = parts[1], int(parts[2]), parts[3]
                hits[path].append((len(terms(text) & keywords), line))
            parents = {str(PurePosixPath(path).parent) for path in patches}
            ranked = sorted(hits, key=lambda path: (-max(score for score, _ in hits[path]),
                            str(PurePosixPath(path).parent) not in parents, path))
            for path in ranked[:4]:
                lines = git(directory, 'show', f'{head}:{path}').decode('utf-8', errors='replace').splitlines()
                score, index = max(hits[path])
                if not lines or not score:
                    continue
                first, last = excerpts(lines, index, 6)
                selected_source.append(f'{path}:{first}-{last}')
    return {'rules': selected_rules, 'context': selected_source}
