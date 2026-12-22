"""The sea and the rigging: hero and footer waves, and the homepage depth lines.

Browser behaviour (the pinned scroll) is checked by hand; these guard the markup the
script and stylesheets rely on, and the reduced-motion and no-script fallbacks.
"""
import pathlib
import re

import pytest

from api.index import SITE_CONTENT_ID

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATIC = ROOT / 'static'
def stylesheet(path):
    """A stylesheet without its comments, so a rule's selector is only its selector."""
    return re.sub(r'/\*.*?\*/', '', (STATIC / 'css' / path).read_text(encoding='utf-8'), flags=re.S)


MOTION = stylesheet('motion.css')
INDEX = stylesheet('pages/index.css')
HOME_JS = (STATIC / 'js' / 'home.js').read_text(encoding='utf-8')


# --- Heroes and the footer ----------------------------------------------------------------

@pytest.mark.parametrize('path', ['/about', '/achievements', '/events', '/alumni', '/contact', '/donate'])
def test_every_hero_sits_on_the_sea(client, db, path):
    page = client.get(path).get_data(as_text=True)
    assert page.count('<div class="hero-sea" aria-hidden="true">') == 1, path
    hero = page[page.index('class="hero-image'):]
    assert hero.index('hero-sea') < hero.index('hero-content'), path


def test_team_hero_sits_on_the_sea(client, db):
    db['teams'].insert_one({'team_number': '77628A'})
    assert 'class="hero-sea"' in client.get('/team/77628A').get_data(as_text=True)


@pytest.mark.parametrize('path', ['/about', '/privacy', '/credits'])
def test_footer_sea_is_on_every_page(client, db, path):
    page = client.get(path).get_data(as_text=True)
    sea = re.search(r'<div class="footer-sea" aria-hidden="true">(.*?)</div>\s*<footer>', page, re.S)
    assert sea, path
    assert 'sea-wave--front' in sea.group(1)


def test_the_homepage_has_its_own_sea(client, db):
    """Depth lines and a season course drawn by home.js, in place of the waves."""
    page = client.get('/').get_data(as_text=True)
    assert 'sea-wave' not in page
    assert '<canvas aria-hidden="true">' in page
    assert re.search(r'<script src="/static/js/home\.js[^"]*" defer>', page)
    assert "(prefers-reduced-motion: reduce)" in HOME_JS
    assert "getAttribute('data-motion') === 'reduce'" in HOME_JS


def test_motion_stylesheet_is_linked_after_the_base_styles(client, db):
    page = client.get('/').get_data(as_text=True)
    assert page.index('css/styles.css') < page.index('css/motion.css') < page.index('css/pages/index.css')


# --- Reduced motion -----------------------------------------------------------------------

def animated_selectors(css):
    """Selectors that start an animation, outside the reduced-motion rules."""
    found = set()
    for selectors, body in re.findall(r'([^{}]+)\{([^{}]*)\}', css):
        if not re.search(r'(?<![-\w])animation(?:-name)?:\s*(?!\s|none)', body):
            continue
        for selector in selectors.split(','):
            selector = ' '.join(selector.split())
            if selector and 'data-motion' not in selector:
                found.add(selector)
    return found


def stilled_selectors(css):
    found = set()
    for selectors, body in re.findall(r'([^{}]+)\{([^{}]*)\}', css):
        if 'animation: none' in body:
            found.update(' '.join(s.split()) for s in selectors.split(','))
    return found


@pytest.mark.parametrize('css, only', [(MOTION, None), (INDEX, None)],
                         ids=['motion.css', 'index.css'])
def test_looping_decoration_is_stilled_when_motion_is_reduced(css, only):
    """styles.css cuts animations to an instant, which leaves a loop on its last frame
    (waves pushed aside, the ship off the page); each one needs an explicit `none`, for
    the device setting and for the switch on My Account."""
    stilled = stilled_selectors(css)
    for selector in animated_selectors(css):
        if only and not selector.startswith(only):
            continue
        assert selector in stilled, selector
        assert f'[data-motion="reduce"] {selector}' in stilled, selector


def test_mascot_ship_is_in_the_image_manifest():
    import json
    entry = json.loads((STATIC / 'assets' / 'image-manifest.json').read_text(encoding='utf-8'))['icons/mascot_ship']
    assert (STATIC / entry['src']).is_file()
    assert entry['width'] and entry['height']
