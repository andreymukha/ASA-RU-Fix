import unittest

from tools.corrections import CorrectionError, format_syntax, validate_corrections
from tools.audit import formatting_audit
from tools.locres import parse, serialize
from tests.test_localization_build import resource


class FormatSyntaxTests(unittest.TestCase):
    def test_carousel_timer_names_and_plural_suffix_are_invariant(self):
        for number, source, broken in (
            ('2231370651', 'timer', 'таймер'), ('2244415868', 'dd', 'дд'),
            ('2562636683', 'hh', 'хх'), ('3883943389', 'mm', 'мм'),
            ('1048004200', 'ss', 'SS'), ('1489948782', 's', 'с'),
        ):
            key = 'GraphLiteral\t' + number
            with self.subTest(source=source):
                validate_corrections({key: source}, {key: source}, {key: broken})
                with self.assertRaises(CorrectionError):
                    validate_corrections({key: broken}, {key: source}, {key: broken})

    def test_only_carousel_separator_accepts_one_ascii_space(self):
        key = 'GraphLiteral\t2172022818'
        en, ru = {key: ' ' * 15}, {key: ' ru '}
        for invalid in (' ru ', '', '  ', '\t', '\u00a0'):
            with self.subTest(value=invalid), self.assertRaises(CorrectionError):
                validate_corrections({key: invalid}, en, ru)
        with self.assertRaises(CorrectionError):
            validate_corrections({'n\tk': ' '}, {'n\tk': ' '}, {'n\tk': ' ru '})
        validate_corrections({key: ' '}, en, ru)

    def test_nested_modifiers_escaping_and_legal_repetition(self):
        source = '`{literal`} {N}|plural(one="{Name}",other="{Name} {N}")'
        target = '`{текст`} {N}|plural(one="{Name}",few="{Name} {Name}",other="{N}")'
        self.assertEqual(format_syntax(source), ({'N', 'Name'}, []))
        self.assertEqual(format_syntax('{N}|plural(one = cat, other = cats)')[1], [])
        validate_corrections({'n\tk': target}, {'n\tk': source}, {'n\tk': ''})

    def test_real_broken_plural_and_braces_are_rejected(self):
        pairs = [('{N}', '{ N}'), ('{N}', '{N'),
                 ('{N}|plural(one=x,other=y)', '{N} | plural(one=x,other=y)'),
                 ('{N}|plural(one=x,other=y)', '{N}|plural((one=x,other=y)'),
                 ('{N}|plural(one=x,other=y)', '{N}|plural(one=x,one=y)')]
        for source, target in pairs:
            with self.subTest(target=target), self.assertRaises(CorrectionError):
                validate_corrections({'n\tk': target}, {'n\tk': source}, {'n\tk': ''})

    def test_sequential_printf_and_image_attribute_values(self):
        for source, target in [('%s %d', '%d %s'),
                               ('<img path="/Game/Icon"/>', '<img path="/game/icon"/>')]:
            with self.subTest(target=target), self.assertRaises(CorrectionError):
                validate_corrections({'n\tk': target}, {'n\tk': source}, {'n\tk': ''})
        validate_corrections({'n\tk': '%2$d %1$s'}, {'n\tk': '%1$s %2$d'}, {'n\tk': ''})

    def test_ship_parameters_are_scoped_and_guarded(self):
        for key in ['DT_ShipSkills\tk', 'Content\tk']:
            if key.startswith('DT_'):
                with self.assertRaises(CorrectionError):
                    validate_corrections({key: '[Длительность]'}, {key: '[Duration]'}, {key: ''})
            else:
                validate_corrections({key: '[Камень]'}, {key: '[Stone]'}, {key: ''})

    def test_whole_resource_diagnostics_do_not_require_desired_key(self):
        en = parse(serialize(resource(['a']), {'Content\ta': '{Seconds}'}))
        key = 'Content\ta'
        ru = parse(serialize(en, {key: '{секунды}'}))
        result = formatting_audit(en, ru, ru, {})
        self.assertEqual(result['checked'], 1)
        self.assertEqual(result['findings'][0]['final_flags'], ['arguments'])
        self.assertEqual(result['findings'][0]['category'], 'F')
        fixed = formatting_audit(en, ru, en, {key: '{Seconds}'})
        self.assertEqual(fixed['findings'][0]['category'], 'A')
