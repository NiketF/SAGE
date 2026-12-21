"""Bounded, read-only WRP evidence from the retained scan, not a safety verdict."""
from time import monotonic

# A folder may contain hundreds of thousands of files. Never issue an
# unbounded number of Windows calls on the cleanup response path.
MAX_PROBES = 1024
MAX_SECONDS = 0.5


def collect_wrp(evidence, target, preferred, probe, cancelled, *, max_probes=MAX_PROBES):
    """Check specific action candidates first, then sample the requested scope.

    A checked subtree means every retained file under it returned a result. It
    says nothing about unscanned files, other Windows controls or app ownership.
    """
    if probe is None:
        return [], set(), {'state': 'unavailable', 'files_checked': 0}
    scan = evidence.result
    deadline = monotonic() + MAX_SECONDS
    checked = {}
    covered = set()
    protected = []
    count = 0

    def expired():
        if cancelled():
            raise InterruptedError('Cleanup review stopped')
        return monotonic() >= deadline

    def walk(root):
        nonlocal count
        if root in covered:
            return True
        root_path = scan.path_for(root)
        if root_path is None:
            return False
        complete = True
        # Process one child iterator at a time instead of enqueuing a large tree.
        todo = [iter((root,))]
        seen = set()
        while todo:
            if expired():
                return False
            frn = next(todo[-1], None)
            if frn is None:
                todo.pop()
                continue
            node = scan.records.get(frn)
            if frn in seen or not node or frn in scan.unresolved_frns or node.attributes & 0x400:
                complete = False
                continue
            seen.add(frn)
            if node.is_directory:
                if frn not in covered:
                    todo.append(iter(scan.children.get(frn, ())))
                continue
            if frn not in checked:
                if count >= max_probes:
                    return False
                path = scan.path_for(frn)
                if not path or not evidence.within(path, root_path):
                    complete = False
                    continue
                count += 1
                try:
                    checked[frn] = probe(path)
                except (OSError, ValueError):
                    checked[frn] = None
                if checked[frn] is True:
                    protected.append({'path': path, 'source': 'wrp',
                                      'reason': 'Windows Resource Protection covers this file.'})
            complete &= checked[frn] is not None
        if complete:
            covered.add(root)
        return complete

    def retained_under_target(frn):
        seen = set()
        while frn not in seen:
            record = scan.records.get(frn)
            if frn in scan.unresolved_frns or not record or record.attributes & 0x400:
                return False
            if frn == target['frn']:
                return True
            seen.add(frn)
            frn = record.parent_frn
        return False

    for path in dict.fromkeys(preferred):
        if expired() or count >= max_probes:
            break
        entry = evidence.inspect(path)
        if 'error' not in entry and retained_under_target(entry['frn']):
            walk(entry['frn'])
    complete = walk(target['frn']) and not scan.skipped_records
    return protected, covered, {'state': 'complete' if complete else 'partial',
                                'files_checked': sum(value is not None for value in checked.values())}
