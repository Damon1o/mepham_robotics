"""Admin and shared-control motion (controls, fuse, swipe rows, admin, editors).

The movement itself is checked in a browser; these guard the wiring it depends on.
"""
import pathlib
import re

import pytest

STATIC = pathlib.Path(__file__).resolve().parent.parent / 'static'


def read(path):
    return (STATIC / path).read_text(encoding='utf-8')


@pytest.mark.parametrize('sheet, token', [
    ('css/controls.css', '--ctl-ease-out'),
    ('css/fuse.css', '--fuse-ease-out'),
    ('css/swipe-row.css', '--sr-ease-out'),
])
def test_one_easing_curve(sheet, token):
    assert f'{token}: var(--ease-out-quart);' in read(sheet)


@pytest.mark.parametrize('script', ['js/controls.js', 'js/fuse.js', 'js/swipe-row.js'])
def test_scripts_honour_both_reduced_motion_switches(script):
    source = read(script)
    assert 'window.prefersReducedMotion' in source
    assert "matchMedia('(prefers-reduced-motion" not in source


def test_fuse_has_no_blur_and_steps_down_when_motion_is_reduced():
    assert 'blur(' not in read('css/fuse.css') + read('js/fuse.js')
    assert "reduced() ? 'steps(5, end)' : 'linear'" in read('js/fuse.js')
    assert '[data-motion="reduce"] .is-fuse-armed > svg.fuse-rim' in read('css/fuse.css')


def test_reduced_motion_never_strands_a_toast():
    """A toast is removed on animationend, so no rule may switch its animation off."""
    css = re.sub(r'/\*.*?\*/', '', read('css/admin.css'), flags=re.S)
    for selectors, body in re.findall(r'([^{}]+)\{([^{}]*)\}', css):
        if 'animation: none' not in body:
            continue
        for selector in (s.strip() for s in selectors.split(',')):
            assert selector != '.status-msg' and selector != '.admin-container *', selector


def test_dialogs_close_as_well_as_open():
    assert 'display 0.16s allow-discrete' in read('css/pages/site_editor.css')
    assert '.confirmation-dialog[hidden]' in read('css/admin.css')
    # Escape is not swallowed by a popover that is already on its way out.
    assert '.ctl-pop:not(.is-leaving)' in read('js/site-editor.js')


def test_saves_answer_without_a_success_toast():
    for script in ('js/site-editor.js', 'js/team-editor.js'):
        assert 'bump(before);' in read(script)
    assert '@keyframes admin-shake' in read('css/admin.css')


def test_team_editor_hover_holds_still_when_asked():
    css = read('css/pages/team_editor.css')
    assert '[data-motion="reduce"] .team-picker-list a:hover' in css
    assert '@media (prefers-reduced-motion: reduce)' in css


def test_swipe_rows_catch_a_grab_mid_flight():
    source = read('js/swipe-row.js')
    assert 'if (open || ex) { setOpen(false); settle(0); swallow(); }' in source
    assert "e.type !== 'pointercancel'" in source


@pytest.mark.parametrize('sheet', ['css/admin.css', 'css/controls.css', 'css/pages/site_editor.css'])
def test_transition_tokens_are_not_given_a_second_curve(sheet):
    """--transition-* already carry an easing; adding another voids the whole declaration."""
    assert not re.search(r'var\(--transition-(fast|base)\) (var\(--ease|cubic-bezier|ease|linear)', read(sheet))
