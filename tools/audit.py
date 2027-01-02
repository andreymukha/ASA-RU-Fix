"""Create deterministic, non-semantic review CSVs from official EN/RU LOCRES dumps."""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from tools.corrections import ARGUMENT_NAME_KEYS, format_syntax, placeholders, printf_sequence, richtext, protected_attributes


def formatting_audit(en_resource, ru_resource, final_resource, desired: dict) -> dict:
    """Diagnostic audit of every identity, independent of desired-only guards.

    Findings are candidates, never automatic repairs or publication exceptions.
    Full source strings stay in the local diagnostic artifact, not release notes.
    """
    def indexed(resource):
        return {e.namespace.value + '\t' + e.key.value: e for e in resource.entries}
    en, ru, final = [resource.as_dict() for resource in (en_resource, ru_resource, final_resource)]
    identities = [indexed(resource) for resource in (en_resource, ru_resource, final_resource)]
    findings, dynamic, controls, unchanged, squares = [], 0, 0, 0, 0
    counts = Counter()
    for key in sorted(en.keys() | ru.keys() | final.keys()):
        source, stock, value = en.get(key, ''), ru.get(key, ''), final.get(key, '')
        tokens = placeholders(source)
        dynamic += bool(tokens or re.search(r'\[[A-Za-z][A-Za-z0-9_]+\]', source))
        versions = []
        for label, target in (('stock', stock), ('final', value)):
            flags = []
            if key in ARGUMENT_NAME_KEYS and target != ARGUMENT_NAME_KEYS[key]:
                flags.append('argument_name')
            if tokens != placeholders(target):
                flags.append('arguments')
            if printf_sequence(source) != printf_sequence(target):
                flags.append('printf_order')
            if set(format_syntax(target)[1]) - set(format_syntax(source)[1]):
                flags.append('format_syntax')
            if richtext(source)[0] != richtext(target)[0] or richtext(source)[1] != richtext(target)[1]:
                flags.append('markup')
            if protected_attributes(source) != protected_attributes(target):
                flags.append('attribute_values')
            if key.startswith('DT_ShipSkills\t'):
                square = lambda text: set(re.findall(r'\[([^\[\]\r\n]+)\]', text))
                if square(source) != square(target):
                    flags.append('ship_parameters')
            versions.append(flags)
        control_diff = re.findall(r'[\r\n\t]', source) != re.findall(r'[\r\n\t]', value)
        # Outside the reviewed ship table, brackets can be literal labels such
        # as [Stone], editor key bindings, or custom game substitutions.
        square_diff = re.findall(r'\[[^\[\]\r\n]+\]', source) != re.findall(r'\[[^\[\]\r\n]+\]', value)
        squares += square_diff
        controls += control_diff
        source_errors = format_syntax(source)[1]
        entry = identities[0].get(key)
        hashes = lambda e: [e.namespace_hash, e.key_hash, e.source_hash] if e else None
        same_identity = all(hashes(index.get(key)) == hashes(entry) for index in identities)
        if not same_identity:
            versions[1].append('identity')
        if versions[0] or versions[1] or source_errors or control_diff or square_diff:
            category = 'F'
            decision = 'Investigate call site; static difference alone is not proof of a defect'
            if versions[0] and not versions[1] and key in desired:
                category, decision = 'A', 'Reviewed localization repair applied'
            elif source_errors and re.search(r'\}\|(?:plural|ordinal|gender|hpp)\(', source):
                category, decision = 'C', 'Source syntax or literal notation; call site not established'
            elif not versions[1] and not control_diff and not source_errors and not square_diff:
                category, decision = 'E', 'No remaining formatting difference'
            findings.append({'key': key, 'en': source, 'ru': stock, 'final': value,
                             'category': category, 'decision': decision, 'same_identity': same_identity,
                             'source_identity': hashes(entry), 'stock_flags': versions[0],
                             'final_flags': versions[1], 'source_syntax': source_errors,
                             'control_difference': control_diff, 'square_notation_difference': square_diff})
            counts.update(versions[1])
        else:
            unchanged += 1
    contract_candidates = sum(bool(f['final_flags']) for f in findings)
    return {'checked': len(en.keys() | ru.keys() | final.keys()), 'dynamic': dynamic,
            'control_differences': controls, 'square_notation_differences': squares, 'unflagged': unchanged,
            'finding_count': len(findings), 'contract_candidates': contract_candidates,
            'remaining_flags': dict(counts), 'findings': findings}

ROOT = Path(__file__).resolve().parents[1]
FLAGS = (
    'technical_likely', 'untranslated', 'missing_ru', 'missing_en', 'latin_in_ru',
    'placeholder_mismatch', 'tag_mismatch', 'newline_mismatch',
    'suspicious_length', 'same_en_multiple_ru', 'same_ru_multiple_en',
    'case_suspicious', 'known_bad_term',
)
ALL_FIELDS = (
    'key', 'namespace', 'full_key', 'en', 'ru', 'our_ru', 'already_corrected',
    *FLAGS, 'heuristic_score', 'suspicious', 'flags',
)
SUSPICIOUS_FIELDS = (
    'namespace', 'key', 'full_key', 'en', 'ru', 'our_ru', 'already_corrected',
    'technical_likely', 'untranslated', 'latin_in_ru', 'placeholder_mismatch',
    'tag_mismatch', 'case_suspicious', 'suspicious_length', 'known_bad_term',
    'heuristic_score', 'flags',
)
MISSING_FIELDS = ('namespace', 'key', 'full_key', 'en')
CONSISTENCY_EN_FIELDS = ('en', 'occurrences', 'distinct_ru_count', 'ru_variants')
CONSISTENCY_RU_FIELDS = ('ru', 'occurrences', 'distinct_en_count', 'en_variants')
VARIANT_PREVIEW_LIMIT = 20

# Recognized English UI names, abbreviations, input symbols and measurement units.
# This is a conservative whitelist, not a translation dictionary.
SAFE_LATIN = frozenset('''
    ark asa ui ux fps dlss fsr rtx amd nvidia xbox pc pvp pve pvepvp pvpve pve
    hud xp hp mp sp dps dcdlc dlc p2p mtu cpu gpu ram ssd hdd usb hdmi kb mb gb
    tb pb bps kbps mbps gbps ms sec min hr hrs kg g mg lb lbs cm mm m km mph kph
    c f psi psi rpm hz khz mhz ghz dpi fov rgb hdr id uid url www com net org
    wasd esc tab shift ctrl control alt space enter return backspace delete del
    insert home end pageup pagedown up down left right numpad capslock
'''.split())

TAG_RE = re.compile(r'(?<!<)<\s*(?:(/)?([A-Za-z][\w:.-]*)\b[^<>]*?(/?)|(/))\s*>(?!>)')
TAG_ATTRIBUTE_RE = re.compile(r'([A-Za-z_:][\w:.-]*)\s*=')
BRACE_RE = re.compile(r'\{\s*([A-Za-z_][\w.-]*|\d+)(?:\s*:[^{}]*)?\s*\}')
PRINTF_RE = re.compile(
    r"%(?P<position>\([^)]+\)|\d+\$)?[-+#0 'I]*(?:\d+|\*)?"
    r'(?:\.(?:\d+|\*))?(?:hh|h|ll|l|L|z|j|t)?'
    r'(?P<conversion>[diuoxXfFeEgGaAcsp])'
)
LATIN_RE = re.compile(r'[A-Za-z]{3,}')
URL_RE = re.compile(r'\b(?:https?://|www\.)[^\s<>{}]+', re.IGNORECASE)
INPUT_KEY_RE = re.compile(r'\b(?:Gamepad|Mouse|Keyboard|Controller)_[A-Za-z0-9_+-]+\b', re.IGNORECASE)
CYRILLIC_LOWER_RE = re.compile(r'^[а-яё]')
ASSET_PATH_RE = re.compile(r'(?:^|[\s(])/(?:Game|Script|Engine)/[A-Za-z0-9_./-]+', re.IGNORECASE)
IDENTIFIER_RE = re.compile(r'[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+')
DEBUG_POINT_RE = re.compile(r'\bServerSidePoint\b', re.IGNORECASE)
VARIABLE_DUMP_RE = re.compile(r'^[A-Za-z_][\w.]*\s*[:=]\s*[^\r\n]+$')


def _normalize(value: str) -> str:
    return ' '.join(unicodedata.normalize('NFC', value).split()).casefold()


def _tags(value: str) -> Counter:
    result = Counter()
    for match in TAG_RE.finditer(value):
        closing, name, self_closing, anonymous_close = match.groups()
        if anonymous_close:
            result[('/', '')] += 1
        else:
            body = match.group(0).strip()[1:-1].lstrip().lstrip('/')
            body = re.sub(r'^[A-Za-z][\w:.-]*', '', body, count=1)
            attributes = tuple(sorted(attribute.casefold() for attribute in TAG_ATTRIBUTE_RE.findall(body)))
            result[('/' if closing else ('/' if self_closing else '+'), name.casefold(), attributes)] += 1
    return result


def _placeholders(value: str) -> Counter:
    result = Counter()
    for match in BRACE_RE.finditer(value):
        result['brace:' + match.group(1)] += 1
    escaped_percent = value.replace('%%', '')
    for match in PRINTF_RE.finditer(escaped_percent):
        # Width/precision can differ by language; argument position and value
        # conversion identify the formatting contract.
        position = match.group('position') or ''
        result[f"printf:{position}:{match.group('conversion').lower()}"] += 1
    return result


def _plain(value: str) -> str:
    return BRACE_RE.sub('', TAG_RE.sub('', value)).strip()


def _is_noise(value: str) -> bool:
    text = value.strip()
    if not text or not any(char.isalpha() for char in text):
        return True
    if re.match(r'^(?:https?://|www\.)\S+$', text, re.IGNORECASE):
        return True
    remainder = PRINTF_RE.sub('', BRACE_RE.sub('', text)).replace('%%', '').strip()
    if not remainder or not any(char.isalpha() for char in remainder):
        return True
    if re.fullmatch(r'[A-Z][A-Z0-9._+#/-]{1,11}', remainder):
        return True
    if len(remainder) <= 3 and not re.search(r'\s', remainder):
        return True
    return False


def _latin_in_ru(value: str, namespace: str = '') -> bool:
    if namespace.casefold() in {'inputkeys', 'keyboardkeys', 'controllerkeys', 'keynames'}:
        return False
    text = URL_RE.sub('', _plain(value))
    text = re.sub(r'\b(?:version|ver|build|v)\s*[:#-]?\s*v?\d[\w.+-]*', '', text, flags=re.IGNORECASE)
    text = INPUT_KEY_RE.sub('', text)
    for word in LATIN_RE.findall(text):
        lower = word.casefold()
        if lower in SAFE_LATIN or word.isupper() or word.istitle():
            continue
        if re.search(r'[a-z][A-Z]', word):  # deterministic CamelCase/proper-name shape
            continue
        if re.fullmatch(r'[A-Z]+\d+[A-Z0-9]*', word):
            continue
        if lower in {'true', 'false', 'null', 'none'}:
            continue
        return True
    return False


def _untranslated_noise(value: str) -> bool:
    text = value.strip()
    return _is_noise(text) or re.fullmatch(r'[\d\W_]+', text, re.UNICODE) is not None


def _technical_likely(english: str, russian: str) -> bool:
    """Flag strong structural evidence of internal identifiers or debug dumps."""
    for value in (english, russian):
        text = value.strip()
        if not text:
            continue
        if ASSET_PATH_RE.search(text) or DEBUG_POINT_RE.search(text):
            return True
        if IDENTIFIER_RE.fullmatch(text):
            return True
        if VARIABLE_DUMP_RE.fullmatch(text) and not re.search(r'[А-Яа-яЁё]{3}', text):
            return True
    return False


def _case_suspicious(en: str, ru: str, known_ui: bool) -> bool:
    russian = _plain(ru).strip()
    english = _plain(en).strip()
    if not CYRILLIC_LOWER_RE.match(russian):
        return False
    if not english or re.search(r'[.!?…]\s*$', english):
        return False
    # The source casing is only a weak UI hint; an explicitly verified key can
    # establish a standalone label even when its English source is lowercase.
    english_label = known_ui or (english[:1].isupper() and len(english.split()) <= 8)
    return english_label and len(russian.split()) <= 12


def _mapping(raw: object, path: str) -> dict[str, str]:
    if not isinstance(raw, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in raw.items()):
        raise ValueError(f'{path} must be a JSON object with string keys and values')
    return raw


def _group_alternatives(rows: list[dict], source_field: str, target_field: str) -> dict[str, dict[str, str]]:
    grouped: dict[str, dict[str, str]] = defaultdict(dict)
    for row in rows:
        source, target = row[source_field], row[target_field]
        if not source.strip() or not target.strip():
            continue
        grouped[_normalize(source)].setdefault(_normalize(target), target.strip())
    return {source: values for source, values in grouped.items() if len(values) > 1}


def consistency_reports(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Build one bounded-preview report row for each conflicting nonempty value."""
    def report(source_field: str, target_field: str, variant_field: str, count_field: str) -> list[dict]:
        grouped: dict[str, dict[str, str]] = defaultdict(dict)
        occurrences: Counter = Counter()
        originals: dict[str, str] = {}
        for row in rows:
            source, target = row[source_field].strip(), row[target_field].strip()
            if not source or not target:
                continue
            norm_source, norm_target = _normalize(source), _normalize(target)
            originals.setdefault(norm_source, source)
            occurrences[norm_source] += 1
            grouped[norm_source].setdefault(norm_target, target)
        result = []
        for norm_source, variants in sorted(grouped.items()):
            if len(variants) < 2:
                continue
            ordered = sorted(variants.items(), key=lambda item: (item[0], item[1]))
            result.append({
                source_field: originals[norm_source],
                'occurrences': occurrences[norm_source],
                count_field: len(variants),
                variant_field: json.dumps([value for _, value in ordered[:VARIANT_PREVIEW_LIMIT]],
                                          ensure_ascii=False, separators=(',', ':')),
            })
        return result

    return (
        report('en', 'ru', 'ru_variants', 'distinct_ru_count'),
        report('ru', 'en', 'en_variants', 'distinct_en_count'),
    )


def analyze(en: dict[str, str], ru: dict[str, str], corrections: dict[str, str] | None = None,
            known_bad_terms: list[dict[str, str]] | None = None) -> list[dict]:
    """Return sorted union rows and strictly mechanical diagnostics."""
    corrections = corrections or {}
    known_bad_terms = known_bad_terms or []
    keys = sorted(set(en) | set(ru))
    rows = []
    for full_key in keys:
        namespace, separator, key = full_key.partition('\t')
        if not separator:
            raise ValueError(f'full_key must contain namespace<TAB>key: {full_key!r}')
        rows.append({
            'key': key, 'namespace': namespace, 'full_key': full_key,
            'en': en.get(full_key, ''), 'ru': ru.get(full_key, ''),
            'our_ru': corrections.get(full_key, ''), 'already_corrected': full_key in corrections,
        })

    same_en = _group_alternatives(rows, 'en', 'ru')
    same_ru = _group_alternatives(rows, 'ru', 'en')
    known_terms = {
        term['full_key']: (_normalize(term['en']), _normalize(term['ru']))
        for term in known_bad_terms
    }

    for row in rows:
        english, russian, full_key = row['en'], row['ru'], row['full_key']
        en_norm, ru_norm = _normalize(english), _normalize(russian)
        flags = {
            'technical_likely': _technical_likely(english, russian),
            'untranslated': bool(english and russian and english.strip().casefold() == russian.strip().casefold()),
            'missing_ru': full_key in en and not ru.get(full_key, '').strip(),
            'missing_en': full_key in ru and not en.get(full_key, '').strip(),
            'latin_in_ru': bool(russian and _latin_in_ru(russian, namespace)),
            'placeholder_mismatch': bool(english and russian and _placeholders(english) != _placeholders(russian)),
            'tag_mismatch': bool(english and russian and _tags(english) != _tags(russian)),
            'newline_mismatch': False,
            'suspicious_length': False,
            'same_en_multiple_ru': bool(en_norm and en_norm in same_en),
            'same_ru_multiple_en': bool(ru_norm and ru_norm in same_ru),
            'case_suspicious': False,
            'known_bad_term': False,
        }
        terms = known_terms.get(full_key)
        if terms:
            flags['known_bad_term'] = (en_norm, ru_norm) == terms
        flags['case_suspicious'] = bool(russian and english and _case_suspicious(english, russian, bool(terms)))

        en_newlines, ru_newlines = english.count('\n'), russian.count('\n')
        gap = abs(en_newlines - ru_newlines)
        flags['newline_mismatch'] = bool(gap >= 2 or (
            max(en_newlines, ru_newlines) >= 2 and
            min(en_newlines, ru_newlines) * 2 <= max(en_newlines, ru_newlines)))

        en_length, ru_length = len(_plain(english)), len(_plain(russian))
        if min(en_length, ru_length) >= 20:
            ratio = max(en_length, ru_length) / min(en_length, ru_length)
            flags['suspicious_length'] = ratio >= 8.0

        score = 0
        for flag, weight in (
            ('placeholder_mismatch', 9), ('tag_mismatch', 9), ('known_bad_term', 9),
            ('untranslated', 7), ('latin_in_ru', 5), ('case_suspicious', 4),
            ('suspicious_length', 1),
        ):
            if flags[flag]:
                if flag == 'untranslated' and _untranslated_noise(russian):
                    continue
                if flags['technical_likely'] and flag in {'untranslated', 'latin_in_ru'}:
                    continue
                else:
                    score += weight

        row.update(flags)
        row['heuristic_score'] = score
        row['suspicious'] = score > 0
        row['flags'] = ';'.join(name.upper() for name in FLAGS if flags[name])

    return rows


def write_csv(path: Path, rows: list[dict], fields: tuple[str, ...] | list[str]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8-sig', newline='') as output:
        writer = csv.DictWriter(output, fieldnames=fields, extrasaction='ignore',
                                quoting=csv.QUOTE_MINIMAL, lineterminator='\r\n')
        writer.writeheader()
        for row in rows:
            encoded = {key: ('true' if value is True else 'false' if value is False else value)
                       for key, value in row.items()}
            writer.writerow(encoded)


def _load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f'Cannot read valid JSON from {path}: {exc}') from exc


def run_audit(root: Path = ROOT) -> dict:
    root = Path(root)
    en_path, ru_path = root / 'work/en.json', root / 'work/ru.json'
    en = _mapping(_load_json(en_path), str(en_path))
    ru = _mapping(_load_json(ru_path), str(ru_path))
    corrections = _mapping(_load_json(root / 'data/shootergame_ru.json'), 'data/shootergame_ru.json')
    term_data = _load_json(root / 'data/audit_terms.json')
    terms = term_data.get('known_bad_terms') if isinstance(term_data, dict) else None
    if not isinstance(terms, list) or any(
        not isinstance(term, dict) or not all(isinstance(term.get(field), str) and term[field]
                                              for field in ('full_key', 'en', 'ru'))
        for term in terms
    ):
        raise ValueError('data/audit_terms.json must contain known_bad_terms with full_key, en and ru strings')

    rows = analyze(en, ru, corrections, terms)
    suspicious = [row for row in rows if row['heuristic_score'] > 0]
    suspicious.sort(key=lambda row: (-row['heuristic_score'], row['full_key']))
    consistency_en, consistency_ru = consistency_reports(rows)
    missing_ru = [row for row in rows if row['missing_ru']]
    missing_en = [row for row in rows if row['missing_en']]
    output_dir = root / 'audit'
    write_csv(output_dir / 'all_strings.csv', rows, ALL_FIELDS)
    write_csv(output_dir / 'suspicious.csv', suspicious, SUSPICIOUS_FIELDS)
    write_csv(output_dir / 'missing_ru.csv', missing_ru, MISSING_FIELDS)
    write_csv(output_dir / 'missing_en.csv', missing_en, MISSING_FIELDS)
    write_csv(output_dir / 'consistency_en.csv', consistency_en, CONSISTENCY_EN_FIELDS)
    write_csv(output_dir / 'consistency_ru.csv', consistency_ru, CONSISTENCY_RU_FIELDS)

    flag_counts = Counter(flag for row in rows for flag in FLAGS if row[flag])
    flag_counts['already_corrected'] = sum(row['already_corrected'] for row in rows)
    ignored_reason_flags = ('placeholder_mismatch', 'tag_mismatch', 'case_suspicious', 'suspicious_length', 'known_bad_term')
    technical_excluded = sum(
        row['technical_likely'] and (
            row['latin_in_ru'] or (row['untranslated'] and not _untranslated_noise(row['ru']))
        )
        and not any(row[flag] for flag in ignored_reason_flags)
        for row in rows
    )
    summary = {
        'en_key_count': len(en), 'ru_key_count': len(ru), 'union_key_count': len(rows),
        'suspicious_count': len(suspicious),
        'missing_ru_count': len(missing_ru), 'missing_en_count': len(missing_en),
        'consistency_en_group_count': len(consistency_en),
        'consistency_ru_group_count': len(consistency_ru),
        'technical_likely_excluded_count': technical_excluded,
        'flag_counts': {flag: flag_counts.get(flag, 0) for flag in (*FLAGS, 'already_corrected')},
        'heuristic_score_note': 'Deterministic review-priority score only; not translation quality or semantic judgment.',
        'inputs': {
            'en_sha256': hashlib.sha256(en_path.read_bytes()).hexdigest(),
            'ru_sha256': hashlib.sha256(ru_path.read_bytes()).hexdigest(),
            'desired_sha256': hashlib.sha256((root / 'data/shootergame_ru.json').read_bytes()).hexdigest(),
            'audit_terms_sha256': hashlib.sha256((root / 'data/audit_terms.json').read_bytes()).hexdigest(),
        },
        'outputs': {
            'all_strings_csv_bytes': (output_dir / 'all_strings.csv').stat().st_size,
            'suspicious_csv_bytes': (output_dir / 'suspicious.csv').stat().st_size,
            'missing_ru_csv_bytes': (output_dir / 'missing_ru.csv').stat().st_size,
            'missing_en_csv_bytes': (output_dir / 'missing_en.csv').stat().st_size,
            'consistency_en_csv_bytes': (output_dir / 'consistency_en.csv').stat().st_size,
            'consistency_ru_csv_bytes': (output_dir / 'consistency_ru.csv').stat().st_size,
        },
    }
    (output_dir / 'summary.json').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return summary


def main() -> int:
    summary = run_audit()
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    print(f"CSV files: {ROOT / 'audit'}")
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        print(f'AUDIT ERROR: {exc}', file=sys.stderr)
        raise SystemExit(2)
