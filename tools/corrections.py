"""Strict mechanical validation and optional import of externally reviewed corrections."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from tools.locres import LocresError, load_edits

ROOT = Path(__file__).resolve().parents[1]
BRACES = re.compile(r'(?<!\{)\{([^{}\r\n]+)\}(?!\})')
PRINTF = re.compile(
    r"%(?:\([^)]+\)|\d+\$)?[-+#0 'I]*(?:\d+|\*(?:\d+\$)?)?"
    r'(?:\.(?:\d+|\*(?:\d+\$)?))?(?:hh|h|ll|l|L|z|j|t)?[diuoxXfFeEgGaAcsp]'
)
TAGS = re.compile(r'(?<!<)<\s*(?:(/)?([A-Za-z][\w:.-]*)\b([^<>]*?)|(/))\s*>(?!>)')
ATTRIBUTES = re.compile(r'([A-Za-z_:][\w:.-]*)\s*=')
VOID_TAGS = frozenset({'br', 'img', 'hr', 'wbr', 'input'})
# CTATIMER builds the inner countdown before formatting the outer message.
# ReplaceTimeCode joins the number and English unit with one ASCII space.
TIMER_SEPARATOR = 'GraphLiteral\t2172022818'
TIMER_LITERALS = {
    'GraphLiteral\t2231370651': 'timer',
    'GraphLiteral\t2244415868': 'dd',
    'GraphLiteral\t2562636683': 'hh',
    'GraphLiteral\t3883943389': 'mm',
    'GraphLiteral\t1048004200': 'ss',
    TIMER_SEPARATOR: ' ',
    'GraphLiteral\t1489948782': 's',  # plural suffix
}


def format_syntax(value: str) -> tuple[set[str], list[str]]:
    """Scan FText arguments and nested modifiers, respecting backtick escapes.

    This validates static patterns only. It cannot verify values passed by a widget.
    Modifier branch vocabularies may differ between cultures.
    """
    args, errors = set(), []
    text = re.sub(r'`[{}|`]', ' ', value)
    # Legacy doubled braces are ambiguous without the formatting call site.
    text = re.sub(r'\{\{[^{}]*\}\}', '', text)
    for match in re.finditer(r'\{([^{}\r\n]*)\}', text):
        name = match.group(1)
        args.add(name)
        if name != name.strip():
            errors.append('argument has boundary whitespace')
    remainder = re.sub(r'\{[^{}\r\n]*\}', '', text)
    if '{' in remainder or '}' in remainder:
        errors.append('unbalanced braces')
    if re.search(r'\}\s+\|\s*(?:plural|ordinal|gender|hpp)\(', text) or re.search(
            r'\}\|\s+(?:plural|ordinal|gender|hpp)\(', text):
        errors.append('whitespace detaches argument modifier')
    if re.search(r'\}\|(?:plural|ordinal|gender|hpp)\b(?!\()', text):
        errors.append('modifier requires opening parenthesis')
    for match in re.finditer(r'\}\|(plural|ordinal|gender|hpp)\(', text):
        start = match.end()
        depth, quoted, escaped = 1, False, False
        for end in range(start, len(text)):
            char = text[end]
            if escaped:
                escaped = False
                continue
            if char == '\\':
                escaped = True
            elif char == '"':
                quoted = not quoted
            elif not quoted:
                depth += (char == '(') - (char == ')')
                if depth == 0:
                    break
        else:
            errors.append('unclosed argument modifier')
            continue
        body = text[start:end]
        if match.group(1) in ('plural', 'ordinal'):
            # Branch commas inside nested expressions or quoted values are legal.
            branches, begin, nesting, quote = [], 0, 0, False
            for i, char in enumerate(body):
                if char == '"' and (i == 0 or body[i - 1] != '\\'):
                    quote = not quote
                elif not quote:
                    nesting += (char == '(') - (char == ')')
                    if char == ',' and nesting == 0:
                        branches.append(body[begin:i]); begin = i + 1
            branches.append(body[begin:])
            labels = []
            for branch in branches:
                label, sep, _ = branch.strip().partition('=')
                label = label.strip()
                if not sep or label not in {'zero', 'one', 'two', 'few', 'many', 'other'}:
                    errors.append('invalid plural branch')
                labels.append(label)
            if len(set(labels)) != len(labels):
                errors.append('duplicate plural branch')
        elif match.group(1) == 'gender' and not body.strip():
            errors.append('empty gender modifier')
    return args, sorted(set(errors))


def protected_attributes(value: str) -> Counter:
    """Attribute values include case-sensitive asset paths, styles and colors."""
    return Counter((m.group(1), m.group(2)) for tag in TAGS.finditer(value)
                   for m in re.finditer(r'([\w:.-]+)\s*=\s*["\']([^"\']*)["\']', tag.group(0)))


class CorrectionError(LocresError):
    def __init__(self, issues: list[dict]):
        self.issues = issues
        super().__init__('Correction validation failed:\n' + '\n'.join(
            f"{item['kind']}: {item['full_key']!r}: {item['detail']}" for item in issues
        ))


def printf_tokens(value: str) -> list[str]:
    tokens = []
    percent_text = value.replace('%%', '')
    for match in PRINTF.finditer(percent_text):
        # Percent followed by a normal word ("10% food") is not a printf
        # conversion. Compact tokens can be adjacent to the following text.
        token = match.group(0)
        if token.startswith('% ') and re.match(r'% [A-Za-z]{2,}', percent_text[match.start():]):
            continue
        if token.startswith('% ') and match.start() and percent_text[match.start() - 1].isdigit():
            continue
        if token.startswith('% ') and match.end() < len(percent_text) and percent_text[match.end()].isalpha():
            continue
        tokens.append(token)
    return tokens


def placeholders(value: str) -> Counter:
    """Keep FText identities and exact printf positions, types and precision."""
    tokens = Counter('brace:' + name for name in format_syntax(value)[0])
    tokens.update('printf:' + token for token in printf_tokens(value))
    return tokens


def printf_sequence(value: str) -> list[str]:
    return [token for token in printf_tokens(value) if not re.match(r'%\d+\$', token)]


def richtext(value: str) -> tuple[Counter, list[str]]:
    signature, errors, stack = Counter(), [], []
    for match in TAGS.finditer(value):
        closing, name, body, anonymous = match.groups()
        if anonymous:
            signature[('close', '')] += 1
            if not stack:
                errors.append('anonymous closing tag has no opening tag')
            else:
                stack.pop()
            continue
        name = name.casefold()
        attributes = tuple(sorted(attribute.casefold() for attribute in ATTRIBUTES.findall(body)))
        self_closing = body.rstrip().endswith('/') or name in VOID_TAGS
        kind = 'close' if closing else 'void' if self_closing else 'open'
        signature[(kind, name, attributes)] += 1
        if closing:
            if not stack or stack[-1] != name:
                errors.append(f'closing {name!r} does not match the opening tag')
            else:
                stack.pop()
        elif not self_closing:
            stack.append(name)
    if stack:
        errors.append(f'unclosed tags: {stack!r}')
    return signature, errors


def validate_corrections(corrections: dict[str, str], en: dict[str, str], ru: dict[str, str]) -> dict:
    issues = []
    placeholder_count = markup_count = fragment_count = 0
    for key, value in corrections.items():
        def issue(kind, detail):
            issues.append({'full_key': key, 'kind': kind, 'detail': detail})
        if not isinstance(key, str) or key.count('\t') != 1 or not all(key.split('\t')):
            issue('invalid_key', 'expected nonempty namespace<TAB>key')
            continue
        if key not in ru:
            issue('missing_ru_key', 'key is absent from current official RU LOCRES')
        if key not in en:
            issue('missing_en_key', 'key is absent from current official EN LOCRES')
        if not isinstance(value, str) or (not value.strip() and key != TIMER_SEPARATOR):
            issue('invalid_value', 'replacement must be a nonempty string')
            continue
        if key not in en:
            continue
        if key in TIMER_LITERALS and value != TIMER_LITERALS[key]:
            issue('invalid_timer_literal', f'carousel timer requires {TIMER_LITERALS[key]!r}')
        source_tokens, proposed_tokens = placeholders(en[key]), placeholders(value)
        placeholder_count += bool(source_tokens or proposed_tokens)
        if source_tokens != proposed_tokens:
            issue('placeholder_mismatch', f'EN={dict(source_tokens)!r}; proposed={dict(proposed_tokens)!r}')
        # Ship skill templates use a separate game-side replacement mechanism.
        # Brackets elsewhere also contain literal UI labels and key names.
        if key.startswith('DT_ShipSkills\t'):
            square = lambda text: set(re.findall(r'\[([^\[\]\r\n]+)\]', text))
            if square(en[key]) != square(value):
                issue('ship_parameter_mismatch', 'ship skill bracket arguments changed')
        source_syntax = format_syntax(en[key])[1]
        target_syntax = format_syntax(value)[1]
        if set(target_syntax) - set(source_syntax):
            issue('invalid_format', repr(target_syntax))
        # Sequential printf values cannot be reordered like named FText values.
        if printf_sequence(en[key]) != printf_sequence(value):
            issue('printf_order', 'sequential argument types/order changed')
        if protected_attributes(en[key]) != protected_attributes(value):
            issue('attribute_value_mismatch', 'RichText attribute values changed')
        source_tags, source_errors = richtext(en[key])
        proposed_tags, markup_errors = richtext(value)
        markup_count += bool(source_tags or proposed_tags)
        if source_tags != proposed_tags:
            issue('markup_mismatch', f'EN={dict(source_tags)!r}; proposed={dict(proposed_tags)!r}')
        # A stock template can receive an opening tag from an argument, e.g.
        # {color} ... </>. Preserve that source boundary exactly, rather than
        # assuming each localization entry is a complete standalone widget.
        opening_fragment = bool(re.fullmatch(r'\s*<RichColor\s+[^<>]+>\s*', en[key]))
        source_fragment = bool(source_errors and (opening_fragment or
                               (BRACES.match(en[key].lstrip()) and set(source_tags) == {('close', '')})) and
                               source_tags == proposed_tags and source_errors == markup_errors and
                               source_tokens == proposed_tokens)
        fragment_count += source_fragment
        if markup_errors and not source_fragment:
            issue('invalid_markup', '; '.join(markup_errors))
    if issues:
        raise CorrectionError(issues)
    return {'checked': len(corrections), 'placeholder_strings': placeholder_count,
            'richtext_strings': markup_count, 'source_markup_fragments': fragment_count, 'issues': 0}


def merge_candidates(candidates: dict[str, str], existing: dict[str, str],
                     en: dict[str, str], ru: dict[str, str]) -> tuple[dict[str, str], dict]:
    conflicts = [{'full_key': key, 'kind': 'conflict',
                  'detail': f'existing={existing[key]!r}; candidate={value!r}'}
                 for key, value in candidates.items() if key in existing and existing[key] != value]
    if conflicts:
        raise CorrectionError(conflicts)
    duplicates = sum(key in existing for key in candidates)
    validation = validate_corrections(candidates, en, ru)
    merged = dict(sorted({**existing, **candidates}.items()))
    validate_corrections(merged, en, ru)
    return merged, {'candidate_count': len(candidates), 'existing_count': len(existing),
                    'new_count': len(candidates) - duplicates, 'identical_duplicates': duplicates,
                    'total_count': len(merged), 'conflicts': 0, 'invalid_or_missing_keys': 0,
                    'validation': validation}


def verify_applied(corrections: dict[str, str], actual: dict[str, str]) -> dict:
    issues = [{'full_key': key, 'kind': 'correction_not_applied',
               'detail': f'expected={value!r}; actual={actual.get(key)!r}'}
              for key, value in corrections.items() if key not in actual or actual[key] != value]
    if issues:
        raise CorrectionError(issues)
    return {'expected': len(corrections), 'actual': len(corrections), 'mismatches': 0}


def main() -> int:
    from tools.locres import parse
    from tools.translation_data import classify_desired, load_source_identity

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', type=Path, required=True)
    parser.add_argument('--apply', action='store_true', help='Write desired translations after preflight; new keys require explicit accept-source')
    parser.add_argument('--expected-new', type=int)
    parser.add_argument('--expected-total', type=int)
    args = parser.parse_args()
    # Use the stock LOCRES identities retained by the production build, rather
    # than a rebuilt RU dump. New desired keys need a separate explicit review.
    stock_root = ROOT / 'work/source/ShooterGame/Content/Localization/ShooterGame'
    en_path, ru_path = stock_root / 'en/ShooterGame.locres', stock_root / 'ru/ShooterGame.locres'
    en, ru = parse(en_path.read_bytes()), parse(ru_path.read_bytes())
    desired_path = ROOT / 'data/shootergame_ru.json'
    existing = load_edits(desired_path)
    baseline = load_source_identity(ROOT / 'data/source_identity.json')
    classify_desired(existing, en, ru, baseline)
    merged, report = merge_candidates(load_edits(args.candidate), existing,
                                      en.as_dict(), {**en.as_dict(), **ru.as_dict()})
    pending = sorted(set(merged) - set(baseline['resources']['ShooterGame']))
    reviewed = {key: value for key, value in merged.items() if key not in pending}
    report['reviewed_source_counts'] = classify_desired(reviewed, en, ru, baseline)['counts']
    report['pending_source_acceptance'] = pending
    report['source_review_note'] = ('New desired keys require: python -m tools.translation_data accept-source '
                                    '--resource ShooterGame --stock-en PATH --key Namespace<TAB>Key --apply')
    for expected, field in ((args.expected_new, 'new_count'), (args.expected_total, 'total_count')):
        if expected is not None and report[field] != expected:
            raise CorrectionError([{'full_key': '', 'kind': 'unexpected_count',
                                    'detail': f'{field}: expected {expected}, found {report[field]}'}])
    report['inputs_sha256'] = {name: hashlib.sha256(path.read_bytes()).hexdigest()
                              for name, path in (('candidate', args.candidate), ('en', en_path), ('ru', ru_path))}
    if args.apply:
        desired_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    report['applied'] = args.apply
    (ROOT / 'work/import_validation.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report, indent=2))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, LocresError) as exc:
        print(str(exc))
        raise SystemExit(2)
