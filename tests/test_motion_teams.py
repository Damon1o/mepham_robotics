"""Team, group, awards, match feed and skills board motion.

Browser behaviour is checked by hand; these guard the rules the stylesheets and
scripts have to keep, and the markup they rely on.
"""
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATIC = ROOT / 'static'
OWNED = sorted(
    list((STATIC / 'css' / 'pages' / 'team-layouts').glob('*.css'))
    + list((STATIC / 'css' / 'pages' / 'awards').glob('*.css'))
    + list((STATIC / 'css' / 'pages' / 'group-layouts').glob('*.css'))
    + [STATIC / 'css' / p for p in ('pages/team.css', 'pages/group.css', 'pages/skills-board.css',
                                    'match-feed.css', 'scouting.css')])


def stylesheet(path):
    return re.sub(r'/\*.*?\*/', '', path.read_text(encoding='utf-8'), flags=re.S)


def script(name):
    return (STATIC / 'js' / name).read_text(encoding='utf-8')


@pytest.mark.parametrize('path', OWNED, ids=lambda p: p.name)
def test_transitions_name_their_properties(path):
    for value in re.findall(r'(?<![-\w])transition:\s*([^;}]+)', stylesheet(path)):
        for part in re.sub(r'\([^()]*\)', '', value.replace('var(--transition', 'DUR(')).split(','):
            first = (part.split() or [''])[0]
            assert first == 'none' or (re.fullmatch(r'[a-z-]+', first) and first not in ('all', 'width')), value


def test_shimmer_and_shine_loops_are_gone():
    css = stylesheet(STATIC / 'css' / 'pages' / 'team.css')
    assert 'shimmer' not in css and 'role-shine' not in css
    assert 'infinite' not in css


@pytest.mark.parametrize('name, selector', [
    ('pages/awards/banners.css', '.banner.is-brushed'),
    ('pages/awards/banners.css', '.banner:nth-child(even)'),
    ('pages/team-layouts/tabs.css', '.hub-panel'),
])
def test_animations_are_stilled_under_both_switches(name, selector):
    css = stylesheet(STATIC / 'css' / name)
    stilled = set()
    for selectors, body in re.findall(r'([^{}]+)\{([^{}]*)\}', css):
        if 'animation: none' in body:
            stilled.update(' '.join(s.split()) for s in selectors.split(','))
    assert selector in stilled
    assert f'[data-motion="reduce"] {selector}' in stilled


@pytest.mark.parametrize('name', ['team.js', 'match-feed.js', 'skills-board.js'])
def test_scripts_ask_about_reduced_motion_when_they_move_things(name):
    assert 'window.prefersReducedMotion' in script(name)


def test_bars_slide_without_changing_width():
    for name in ('team.js', 'match-feed.js'):
        js = script(name)
        assert 'translate' in js
        assert not re.search(r'animate\([^)]*width', js)


def test_clickable_team_cards_lift(client, db):
    db['teams'].insert_one({'team_number': '77628A', 'layout': 'tabs',
                            'members': [{'member_id': 'm1', 'name': 'Ada'}]})
    page = client.get('/team/77628A').get_data(as_text=True)
    assert 'class="hub-tile lift-card"' in page
    # Nobody here has a member page, so the roster card is not clickable and does not lift.
    assert 'class="roster-card"' in page
