import os

import xbmcaddon

from kodimate import l10n


def test_strings_loaded_true_when_sentinel_string_resolves():
    assert l10n.strings_loaded(xbmcaddon.Addon()) is True


def test_strings_loaded_false_when_kodi_returns_empty(strings_missing):
    assert l10n.strings_loaded(xbmcaddon.Addon()) is False


def test_restart_message_is_hard_coded_plain_english():
    # Must not come from strings.po: that is exactly what is missing.
    assert 'restart Kodi' in l10n.RESTART_MESSAGE
    assert l10n.RESTART_HEADING == 'Kodimate'


def test_format_localized_substitutes_placeholder():
    assert l10n.format_localized('%d min ago', 5) == '5 min ago'
    assert l10n.format_localized('%d channels · %s', (3, 'now')) == '3 channels · now'


def test_format_localized_empty_template_returns_value():
    assert l10n.format_localized('', 5) == '5'
    assert l10n.format_localized('', 'Acme') == 'Acme'


def test_format_localized_empty_template_joins_tuple_values():
    assert l10n.format_localized('', (3, 'now')) == '3 now'


def test_format_localized_template_without_placeholder_returns_value():
    # Stale or untranslated strings.po without the '%s' slot.
    assert l10n.format_localized('Next', 'News') == 'News'


def test_format_localized_bad_placeholder_returns_value():
    assert l10n.format_localized('100% %s', 'x') == 'x'
    assert l10n.format_localized('%d days', 'abc') == 'abc'


_PO = (
    'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
    'msgctxt "#32000"\nmsgid "Kodimate"\nmsgstr ""\n\n'
    'msgctxt "#32150"\nmsgid "Newest"\nmsgstr ""\n\n'
    'msgctxt "#32007"\nmsgid "Other"\nmsgstr ""\n'
)


def _po(tmp_path):
    path = tmp_path / 'strings.po'
    path.write_text(_PO, encoding='utf-8')
    return str(path)


def test_newest_string_id_reads_highest_msgctxt(tmp_path):
    assert l10n.newest_string_id(_po(tmp_path)) == 32150


def test_newest_string_id_missing_file_is_none(tmp_path):
    assert l10n.newest_string_id(str(tmp_path / 'nope.po')) is None


def test_strings_loaded_with_po_true_when_newest_string_resolves(tmp_path):
    assert l10n.strings_loaded(xbmcaddon.Addon(), _po(tmp_path)) is True


def test_strings_loaded_false_when_kodi_has_stale_strings(tmp_path, monkeypatch):
    # Add-on updated by copying files while Kodi ran: Kodi still holds the
    # previous version's strings, so the sentinel resolves but a string added
    # in this version does not.
    original = xbmcaddon.Addon.getLocalizedString
    monkeypatch.setattr(xbmcaddon.Addon, 'getLocalizedString',
                        lambda self, i: '' if i == 32150 else original(self, i))
    assert l10n.strings_loaded(xbmcaddon.Addon(), _po(tmp_path)) is False


def test_strings_loaded_with_unreadable_po_falls_back_to_sentinel(tmp_path):
    assert l10n.strings_loaded(xbmcaddon.Addon(), str(tmp_path / 'nope.po')) is True


def test_shipped_strings_po_contains_sentinel():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    po = os.path.join(root, 'resources', 'language', 'resource.language.en_gb', 'strings.po')
    with open(po, encoding='utf-8') as f:
        text = f.read()
    assert 'msgctxt "#%d"\nmsgid "Kodimate"' % l10n.SENTINEL_STRING_ID in text
    assert l10n.newest_string_id(po) >= l10n.SENTINEL_STRING_ID
