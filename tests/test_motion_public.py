"""Motion on the public pages: events, contact, donate, alumni, achievements, member
pages, about and the 404 game."""
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATIC = ROOT / 'static'
PAGES = ['about', 'achievements', 'events', 'alumni', 'donate', 'contact', 'people', 'branding',
         'construction', 'hat-toss']


def read(path):
    return path.read_text(encoding='utf-8')


def css(name):
    return re.sub(r'/\*.*?\*/', '', read(STATIC / 'css' / 'pages' / f'{name}.css'), flags=re.S)


def js(name):
    return read(STATIC / 'js' / f'{name}.js')


def rules(sheet):
    return [(' '.join(selector.split()), body) for selectors, body in re.findall(r'([^{}]+)\{([^{}]*)\}', sheet)
            for selector in selectors.split(',')]


@pytest.mark.parametrize('name', PAGES)
def test_transitions_name_their_properties_and_leave_layout_alone(name):
    layout = {'all', 'width', 'height', 'top', 'left', 'margin', 'padding', 'background-position'}
    for value in re.findall(r'(?<![-\w])transition:\s*([^;}]+)', css(name)):
        for part in re.sub(r'\([^()]*\)', '', value.replace('var(--transition', 'DUR(')).split(','):
            first = (part.split() or [''])[0]
            assert first == 'none' or (re.fullmatch(r'[a-z-]+', first) and first not in layout), value


@pytest.mark.parametrize('name', PAGES)
def test_loops_are_stilled_under_both_switches(name):
    sheet = css(name)
    stilled = {selector.split('{')[-1].strip() for selector, body in rules(sheet) if re.search(r'animation:\s*none', body)}
    for selector, body in rules(sheet):
        if re.search(r'(?<![-\w])animation:[^;]*\binfinite\b', body):
            assert selector in stilled, selector
            assert f'[data-motion="reduce"] {selector}' in stilled, selector


def test_live_markers_share_one_beat():
    for template, marker in [('events', 'ev-pulse'), ('event', 'ev-pulse'), ('donate', 'dn-now-pulse'),
                             ('achievements', 'ach-live-dot')]:
        page = read(ROOT / 'templates' / f'{template}.html')
        assert re.findall(rf'class="{marker}[^"]*"', page), template
        assert all('pulse-live' in found for found in re.findall(rf'class="{marker}[^"]*"', page))
    assert 'var(--pulse-time)' in css('contact')
    for name in ('events', 'donate', 'achievements', 'contact'):
        assert not re.search(r'@keyframes (ev-pulse|dn-pulse|ach-pulse|stationPulse)', css(name))


def test_cards_that_open_nothing_do_not_lift():
    for name, selector in [('about', '.about-value-card:hover'), ('about', '.about-subteam-card:hover'),
                           ('about', '.about-culture-card:hover'), ('donate', '.dn-tier:hover'),
                           ('donate', '.dn-impact-list li:hover'), ('achievements', '.ach-trophy:hover'),
                           ('achievements', '.ach-roll-row:hover')]:
        assert selector not in [found for found, _ in rules(css(name))], selector


def test_the_honor_plaque_no_longer_shines_on_a_loop():
    assert 'pf-shine' not in css('people')


def test_the_calendar_slides_by_which_month_is_later_and_the_last_click_wins():
    script = js('events')
    assert "is > was ? 'next' : 'prev'" in script
    assert 'if (token !== navToken) return;' in script
    assert 'growFrom(panel, button)' in script


@pytest.mark.parametrize('name', ['events', 'achievements', 'alumni', 'donate', 'hat-toss'])
def test_scripted_motion_asks_both_switches_when_it_moves(name):
    script = js(name)
    assert 'prefersReducedMotion()' in script
    assert "matchMedia('(prefers-reduced-motion" not in script


def test_the_hat_toss_meter_grows_with_a_transform():
    assert "el('bar').style.width" not in js('hat-toss')
    assert 'scaleX(' in js('hat-toss')
    assert 'transition: width' not in css('hat-toss')


def test_the_404_page_loads_the_motion_switch_before_the_game():
    page = read(ROOT / 'templates' / '404.html')
    assert page.index('js/theme.js') < page.index('js/hat-toss.js')
