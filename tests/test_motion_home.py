"""Homepage action motion: what answers a touch, and what rests when it is not seen.

The movement itself is checked in a browser; these guard the hooks and the fallbacks.
"""
import datetime
import pathlib
import re

from api import index as app_module

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATIC = ROOT / 'static'
INDEX = re.sub(r'/\*.*?\*/', '', (STATIC / 'css' / 'pages' / 'index.css').read_text(encoding='utf-8'), flags=re.S)
HOME = (STATIC / 'js' / 'home.js').read_text(encoding='utf-8')
VOYAGE = (STATIC / 'js' / 'voyage.js').read_text(encoding='utf-8')


def test_index_transitions_name_their_properties():
    for value in re.findall(r'(?<![-\w])transition:\s*([^;}]+)', INDEX):
        first = value.split()[0]
        assert first != 'all' and not first.startswith(('var(', '0')), value
        assert not re.search(r'\b(left|top|width|height|margin|padding)\b', value), value
    assert 'cta-donate-btn::before' not in INDEX   # the shimmer


def test_only_clickable_things_move_on_hover():
    assert '.stat-item:hover' not in INDEX
    assert '.fundraiser-card:hover' not in INDEX
    assert 'is-reached:hover' not in INDEX


def test_latest_cards_lift(client, db):
    db['competitions'].insert_one({'name': 'Last', 'kind': 'competition',
                                   'date': app_module.club_now() - datetime.timedelta(days=9)})
    db['awards'].insert_one({'title': 'Excellence Award', 'count': 2})
    page = client.get('/').get_data(as_text=True)
    assert 'class="lift-card"' in page


def test_loops_rest_off_screen():
    paused = INDEX[INDEX.index('.is-offscreen .sea-wave'):]
    paused = paused[:paused.index('}')]
    for loop in ('rig-helm', 'rig-cog', 'voyage-ship img', 'sponsor-strip-track', 'carousel-track'):
        assert f'.is-offscreen .{loop}' in paused
    assert 'animation-play-state: paused' in paused
    assert "classList.toggle('is-offscreen'" in HOME


def test_scripts_ask_for_reduced_motion_as_they_move():
    assert 'window.prefersReducedMotion()' in HOME
    assert VOYAGE.count('window.prefersReducedMotion()') == 2
    # The strip is only dragged while its loop exists; otherwise it scrolls natively.
    assert "slide = still() ? null : track.getAnimations()[0]" in HOME
    assert '[data-motion="reduce"] .scores .games button' in INDEX


def test_live_dot_uses_the_shared_pulse(client, db):
    assert 'live-pulse' not in INDEX
    assert 'class="live-dot pulse-live"' in (ROOT / 'templates' / 'index.html').read_text(encoding='utf-8')
