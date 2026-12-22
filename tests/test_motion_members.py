"""Member area motion: pending and confirmed states, transforms only, both reduced-motion switches.

The moving itself is checked in a browser; these guard the rules the scripts and styles rely on.
"""
import re

import pytest

from tests.test_motion import STATIC, animated_selectors, stilled_selectors, stylesheet

SHEETS = ('pages/resources.css', 'pages/account.css', 'pages/login.css', 'pages/guide.css', 'tour.css')


def script(name):
    return (STATIC / 'js' / name).read_text(encoding='utf-8')


@pytest.mark.parametrize('name', SHEETS)
def test_member_animations_are_stilled_by_both_switches(name):
    css = re.sub(r'@keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*\s*\}', '', stylesheet(name))
    stilled = stilled_selectors(css)
    for selector in animated_selectors(css):
        assert selector in stilled, selector
        assert f'[data-motion="reduce"] {selector}' in stilled, selector


@pytest.mark.parametrize('name', SHEETS)
def test_member_transitions_leave_layout_alone(name):
    for value in re.findall(r'(?<![-\w])transition:\s*([^;}]+)', stylesheet(name)):
        moved = [part.split()[0] for part in re.sub(r'\([^()]*\)', '', value).split(',')]
        assert 'all' not in moved, value
        assert not {'left', 'top', 'margin', 'padding'} & set(moved), value
        # The spotlight is the one thing whose size has to ease (tour.css says why).
        if name != 'tour.css':
            assert not {'width', 'height'} & set(moved), value


def test_sign_in_is_only_stamped_after_the_server_answers():
    js = script('hub-sheets.js')
    act = js[js.index('function act('):js.index('// --- Meeting sign-in')]
    assert act.index('busy(button, true)') < act.index('.then(data => redraw(') < act.index('.catch(')
    redraw = js[js.index('function redraw('):js.index('function act(')]
    assert redraw.index('swap(section, data)') < redraw.index('window.stampIn')
    assert js.count('window.stampIn') == redraw.count('window.stampIn')


def test_the_tour_draws_only_the_newest_step():
    js = script('tour.js')
    show = js[js.index('function show('):js.index('function draw(')]
    assert show.index('clearTimeout(pending)') < show.index('pending = setTimeout(')
    assert 'clearTimeout(pending)' in js[js.index('function hide('):js.index('function show(')]


def test_guide_progress_bar_is_drawn_without_scripts(client, make_user):
    make_user(username='newbie', password='newbie-password', email='newbie@example.com')
    client.post('/login', data={'username': 'newbie', 'password': 'newbie-password'})
    page = client.get('/guide').get_data(as_text=True)
    assert 'role="progressbar"' in page and 'transform="translate(-100' in page


@pytest.mark.parametrize('name', SHEETS)
def test_animations_do_not_borrow_a_transition_token(name):
    """--transition-* carries its own easing, so `animation: x var(--transition-base) var(--ease-…)`
    is invalid and the browser drops it silently."""
    assert not re.search(r'animation:[^;}]*var\(--transition', stylesheet(name))
