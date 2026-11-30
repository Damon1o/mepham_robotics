"""Selectable team page layouts: site default, per-season team override, editor picker."""
import os

import pytest
from bson import ObjectId

import api.index as app_module
from api import site_content

EXTRA = {'classic': 'Classic Stack', 'spotlight': 'Robot Spotlight'}


@pytest.fixture
def setup(db, make_user):
    alice = make_user(username='alice', password='alice-password', email='alice@example.com')
    make_user(username='mallory', password='mallory-password', email='m@example.com')
    old = db['teams'].insert_one({'team_number': '77628L', 'season': '2024-25', 'specs': {},
                                  'members': [{'member_id': 'm1', 'name': 'Alice', 'user_id': str(alice['_id'])}]})
    new = db['teams'].insert_one({'team_number': '77628L', 'season': '2025-26', 'specs': {},
                                  'members': [{'member_id': 'm2', 'name': 'Alice', 'user_id': str(alice['_id'])}]})
    group = db['teams'].insert_one({'kind': 'group', 'team_number': 'media', 'title': 'Media',
                                    'members': [{'member_id': 'm3', 'name': 'Alice', 'user_id': str(alice['_id'])}]})
    return {'old': str(old.inserted_id), 'new': str(new.inserted_id), 'group': str(group.inserted_id)}


def login(client, username, password):
    client.post('/login', data={'username': username, 'password': password})
    return client


def set_default(db, layout):
    db['site_metadata'].update_one({'_id': 'site_content'}, {'$set': {'values.teams.layout': layout}}, upsert=True)


def resolve(team):
    with app_module.app.test_request_context():
        return app_module.team_layout(team)


# --- resolution -------------------------------------------------------------

def test_every_layout_has_a_template_and_stylesheet():
    for key in site_content.TEAM_LAYOUTS:
        assert os.path.exists(f'templates/team_layouts/{key}.html'), key
        if key != 'classic':
            assert os.path.exists(f'static/css/pages/team-layouts/{key}.css'), key


def test_classic_is_the_default(db):
    assert resolve({'team_number': '1A'}) == 'classic'


def test_team_pick_beats_site_default(db, monkeypatch):
    monkeypatch.setattr(site_content, 'TEAM_LAYOUTS', EXTRA)
    set_default(db, 'spotlight')
    assert resolve({'team_number': '1A'}) == 'spotlight'
    assert resolve({'team_number': '1A', 'layout': 'classic'}) == 'classic'


def test_removed_layout_falls_back(db, monkeypatch):
    monkeypatch.setattr(site_content, 'TEAM_LAYOUTS', EXTRA)
    set_default(db, 'spotlight')
    assert resolve({'team_number': '1A', 'layout': 'gone'}) == 'spotlight'
    monkeypatch.setattr(site_content, 'TEAM_LAYOUTS', {'classic': 'Classic Stack'})
    assert resolve({'team_number': '1A', 'layout': 'gone'}) == 'classic'


def test_groups_never_use_team_layouts(db, monkeypatch):
    monkeypatch.setattr(site_content, 'TEAM_LAYOUTS', EXTRA)
    set_default(db, 'spotlight')
    assert resolve({'kind': 'group', 'team_number': 'media', 'layout': 'spotlight'}) == site_content.DEFAULT_GROUP_LAYOUT


# --- rendering --------------------------------------------------------------

def test_page_renders_inside_layout_wrapper(client, setup):
    body = client.get('/team/77628L').data.decode()
    assert 'data-layout="classic"' in body
    assert 'Competition Awards' in body
    assert 'team-layouts/' not in body  # classic needs no extra stylesheet


def test_group_page_renders_a_group_layout(client, setup):
    body = client.get('/team/media').data.decode()
    assert f'data-layout="{site_content.DEFAULT_GROUP_LAYOUT}"' in body


def test_classic_keeps_skills_out_of_the_hero(client, setup, monkeypatch):
    monkeypatch.setenv('ROBOTEVENTS_TOKEN', 'x')
    body = client.get('/team/77628L').data.decode()
    hero = body[body.index('class="hero-image'):body.index('class="breadcrumb')]
    assert 'skills-panel' not in hero
    assert body.index('id="skills-panel"') < body.index('Competition Awards') < body.index('id="results-section"')


# --- 02 Scoreboard ----------------------------------------------------------

def scoreboard_page(client, db, setup, **fields):
    db['teams'].update_one({'_id': ObjectId(setup['new'])}, {'$set': {'layout': 'scoreboard', **fields}})
    return client.get('/team/77628L').data.decode()


def board_of(body):
    start = body.index('class="sb-board"')
    return body[start:body.index('</header>', start)]


def test_scoreboard_board_needs_no_live_data(client, db, setup, monkeypatch):
    # Production runs without a RobotEvents token; the board must still be full.
    monkeypatch.delenv('ROBOTEVENTS_TOKEN', raising=False)
    db['awards'].insert_many([
        {'team_number': '77628L', 'title': 'Excellence Award', 'count': 2, 'sort': 1},
        {'team_number': '77628L', 'title': 'Think Award', 'count': 1, 'sort': 2}])
    body = scoreboard_page(client, db, setup, worlds_appearances=2, since=2019)
    assert 'css/pages/team-layouts/scoreboard.css' in body
    assert 'class="hero-image' not in body and 'skills-panel' not in body and 'sb-live' not in body
    board = board_of(body)
    for label, value in (('Awards', '3'), ('Worlds', '2&times;'), ('Members', '1'), ('Seasons', '2'),
                         ('Since', '2019')):
        assert f'>{label}</dt>' in board and f'>{value}</dd>' in board, label
    assert 'Top honor' in board and 'Excellence Award &times;2' in board
    order = [body.index(marker) for marker in ('class="sb-board"', 'Competition Awards', 'id="team"')]
    assert order == sorted(order)


def test_scoreboard_board_skips_what_a_team_lacks(client, db, setup):
    board = board_of(scoreboard_page(client, db, setup))
    assert '>Awards</dt>' in board and '>0</dd>' in board  # a scoreboard shows zero
    for missing in ('Worlds', 'Since', 'Top honor'):
        assert missing not in board, missing


def test_scoreboard_adds_live_rows_under_the_board(client, db, setup, monkeypatch):
    monkeypatch.setenv('ROBOTEVENTS_TOKEN', 'x')
    body = scoreboard_page(client, db, setup)
    order = [body.index(marker) for marker in
             ('class="sb-board"', 'class="sb-live"', 'id="skills-panel"', 'id="scoreboard-band"',
              'Competition Awards', 'id="results-section"', 'id="team"')]
    assert order == sorted(order)


# --- 03 Robot Spotlight -----------------------------------------------------

def spotlight(db, setup, **fields):
    db['teams'].update_one({'_id': ObjectId(setup['new'])}, {'$set': {'layout': 'spotlight', **fields}})


def test_spotlight_leads_with_the_robot(client, db, setup):
    spotlight(db, setup, stl_path='https://blob.example/robot.stl', specs={'intake': 'Flex Wheel'},
              events=[{'name': 'States', 'photos': ['static/a.png', 'static/b.png']}])
    body = client.get('/team/77628L').data.decode()
    assert 'css/pages/team-layouts/spotlight.css' in body
    assert 'team-titlebar' in body and 'class="hero-image' not in body
    order = [body.index(marker) for marker in
             ('team-titlebar', 'id="robot-viewer"', 'Technical Specifications', 'robot-photos-strip',
              'Competition Awards', 'id="team"')]
    assert order == sorted(order)
    stage = body[body.index('class="spotlight-stage"'):body.index('robot-photos-strip')]
    assert 'id="robot-viewer"' in stage and 'Flex Wheel' in stage
    assert body.count('robot-photos-item') == 2 and 'viewer-gallery' not in body  # strip only, no second gallery


def test_spotlight_uses_photos_when_there_is_no_model(client, db, setup):
    spotlight(db, setup, events=[{'name': 'States', 'photos': ['static/a.png']}])
    body = client.get('/team/77628L').data.decode()
    assert 'team-titlebar' in body and 'viewer-gallery' in body
    assert 'robot-photos-strip' not in body


def test_spotlight_without_robot_media_falls_back_to_classic(client, db, setup):
    spotlight(db, setup)
    body = client.get('/team/77628L').data.decode()
    assert 'data-layout="spotlight"' in body
    assert 'class="hero-image' in body and 'team-titlebar' not in body and 'spotlight-stage' not in body
    assert body.count('Competition Awards') == 1


# --- 04 Meet the Team -------------------------------------------------------

def meet_page(client, db, setup, **fields):
    db['teams'].update_one({'_id': ObjectId(setup['new'])}, {'$set': {'layout': 'meet', **fields}})
    return client.get('/team/77628L').data.decode()


def test_meet_leads_with_the_people(client, db, setup, monkeypatch):
    monkeypatch.setenv('ROBOTEVENTS_API_KEY', 'x')
    body = meet_page(client, db, setup, journey=[{'date': 'Sep 2025', 'title': 'Kickoff'}])
    assert 'css/pages/team-layouts/meet.css' in body
    assert 'class="crew-header"' in body and 'class="hero-image' not in body
    order = [body.index(marker) for marker in
             ('class="crew-header"', 'id="team"', 'teamcta-band', 'Kickoff', 'Competition Awards',
              'id="skills-panel"', 'id="results-section"')]
    assert order == sorted(order)
    assert body.count('Competition Awards') == 1


def test_meet_header_shows_faces_and_counts_the_rest(client, db, setup):
    members = [{'member_id': f'm{i}', 'name': f'Pat Lee{i}'} for i in range(11)]
    header = meet_page(client, db, setup, members=members)
    start = header.index('class="crew-header"')
    header = header[start:header.index('</header>', start)]
    assert header.count('crew-face crew-face--initials') == 8
    assert '+3' in header and 'Meet the 11' in header and 'href="#team"' in header


def test_meet_without_members_falls_back_to_classic(client, db, setup):
    body = meet_page(client, db, setup, members=[])
    assert 'data-layout="meet"' in body
    assert 'class="hero-image' in body and 'crew-header' not in body


# --- 05 Dossier -------------------------------------------------------------

def dossier_page(client, db, setup, **fields):
    db['teams'].update_one({'_id': ObjectId(setup['new'])}, {'$set': {'layout': 'dossier', **fields}})
    return client.get('/team/77628L').data.decode()


def rail_of(body):
    return body[body.index('class="dossier-rail"'):body.index('class="dossier-main"')]


def test_dossier_rail_holds_the_quick_facts(client, db, setup):
    db['awards'].insert_one({'team_number': '77628L', 'title': 'Design Award', 'count': 2, 'sort': 1})
    body = dossier_page(client, db, setup, division='High School', since=2020, worlds_appearances=1,
                        specs={'drive_train': 'X-Drive'}, notebook_link='https://example.com/nb')
    assert 'css/pages/team-layouts/dossier.css' in body
    assert 'class="dossier-head"' in body and 'class="hero-image' not in body
    rail = rail_of(body)
    for fact in ('High School', '2025-26', '>2</dd>', '1&times;', '2020', 'Design Award &times;2', 'X-Drive',
                 'season-switcher', 'https://example.com/nb', 'https://events.vex.com/teams/V5RC/77628L'):
        assert fact in rail, fact
    # Specs, seasons and the notebook live in the rail only, not a second time below.
    assert 'Technical Specifications' not in body and body.count('season-switcher"') == 1
    assert body.count('Engineering Notebook') == 1


def test_dossier_cad_card_leaves_specs_in_the_rail(client, db, setup):
    body = dossier_page(client, db, setup, stl_path='https://blob.example/robot.stl', specs={'drive_train': 'X-Drive'})
    assert 'id="robot-viewer"' in body and 'cad-specs' not in body
    assert body.count('X-Drive') == 1 and 'X-Drive' in rail_of(body)


def test_dossier_main_column_order(client, db, setup, monkeypatch):
    monkeypatch.setenv('ROBOTEVENTS_API_KEY', 'x')
    body = dossier_page(client, db, setup, journey=[{'date': 'Sep 2025', 'title': 'Kickoff'}])
    assert 'id="skills-panel"' in rail_of(body)
    main = body[body.index('class="dossier-main"'):]
    order = [main.index(marker) for marker in
             ('Competition Awards', 'id="scoreboard-band"', 'id="results-section"', 'id="team"',
              'robot-showcase', 'Kickoff', 'teamcta-band')]
    assert order == sorted(order)
    assert body.count('Competition Awards') == 1


def test_dossier_rail_skips_what_a_team_lacks(client, db, setup):
    rail = rail_of(dossier_page(client, db, setup))
    for missing in ('Division', 'Worlds', 'Since', 'Top honor', 'title">Robot', 'Engineering Notebook'):
        assert missing not in rail, missing
    assert '>Members</dt>' in rail and 'RobotEvents profile' in rail


# --- 06 Tabbed Hub ----------------------------------------------------------

def tabs_page(client, db, setup, **fields):
    db['teams'].update_one({'_id': ObjectId(setup['new'])}, {'$set': {'layout': 'tabs', **fields}})
    return client.get('/team/77628L').data.decode()


def tab_keys(body):
    import re
    return re.findall(r'data-hub-tab="([a-z]+)"', body)


def test_tabs_split_the_page_into_panels(client, db, setup, monkeypatch):
    monkeypatch.setenv('ROBOTEVENTS_API_KEY', 'x')
    body = tabs_page(client, db, setup, specs={'drive_train': 'X-Drive'}, goals=[{'name': 'Win', 'progress': 100}],
                     journey=[{'date': 'Sep 2025', 'title': 'Kickoff'}])
    assert 'css/pages/team-layouts/tabs.css' in body and 'class="hero-image' in body
    assert tab_keys(body) == ['overview', 'results', 'robot', 'team', 'journey']
    # Only Overview is open; the rest start hidden.
    assert 'id="hub-overview" class="hub-panel" role="tabpanel" aria-labelledby="hub-tab-overview" data-hub-panel="overview">' in body
    for key in ('results', 'robot', 'team', 'journey'):
        assert f'data-hub-panel="{key}" hidden>' in body, key

    def panel(key):
        start = body.index(f'id="hub-{key}"')
        end = body.find('role="tabpanel"', body.index('role="tabpanel"', start) + 1)
        return body[start:end if end > 0 else len(body)]
    overview = panel('overview')
    assert 'Competition Awards' in overview and 'id="skills-panel"' in overview and 'class="hub-tiles"' in overview
    assert 'id="results-section"' in panel('results')
    assert 'X-Drive' in panel('robot') and 'id="team"' in panel('team') and 'Kickoff' in panel('journey')
    assert body.count('Competition Awards') == 1


def test_tabs_skip_topics_a_team_lacks(client, db, setup):
    body = tabs_page(client, db, setup)
    assert tab_keys(body) == ['overview', 'team']
    tiles = body[body.index('class="hub-tiles"'):body.index('</nav>', body.index('class="hub-tiles"'))]
    assert 'data-hub-open="team"' in tiles and 'data-hub-open="robot"' not in tiles


def test_tabs_overview_tiles_summarise_stored_data(client, db, setup):
    body = tabs_page(client, db, setup, nickname='Hydra', specs={'drive_train': 'X-Drive'},
                     goals=[{'name': 'A', 'progress': 100}, {'name': 'B', 'progress': 40}],
                     journey=[{'date': '2025', 'title': 'Kickoff'}])
    tiles = body[body.index('class="hub-tiles"'):body.index('</nav>', body.index('class="hub-tiles"'))]
    for text in ('>1</span>', 'member', 'Hydra', 'X-Drive', '1/2', 'goals met', '1 milestones'):
        assert text in tiles, text


# --- 07 Season Timeline -----------------------------------------------------

def timeline_page(client, db, setup, **fields):
    db['teams'].update_one({'_id': ObjectId(setup['new'])}, {'$set': {'layout': 'timeline', **fields}})
    return client.get('/team/77628L').data.decode()


def test_loose_dates_parse():
    parse = app_module.parse_loose_date
    assert parse('Sep 2025').month == 9 and parse('Sept 2025').month == 9
    assert parse('January 12, 2026').day == 12 and parse('Jan. 12, 2026').day == 12
    assert parse('2026-03-01').month == 3 and parse('03/01/2026').day == 1 and parse('2024').year == 2024
    assert parse('Early season') is None and parse('') is None


def test_timeline_merges_milestones_and_events_by_date(client, db, setup):
    import datetime
    db['competitions'].insert_many([
        # Same name a season earlier: must not be picked for 2025-26.
        {'name': 'LI Qualifier', 'date': datetime.datetime(2025, 1, 10), 'location': 'Old Gym'},
        {'name': 'LI Qualifier', 'date': datetime.datetime(2026, 1, 17, 9), 'location': 'Mepham HS'}])
    body = timeline_page(client, db, setup, journey=[
        {'date': 'Build week', 'title': 'Build starts'},  # no date: stays first
        {'date': 'Sep 2025', 'title': 'Kickoff'},
        {'date': 'Feb 2026', 'title': 'Rebuild'}],
        events=[{'name': 'Scrimmage', 'photos': ['static/a.png']},  # no competition: closes the list
                {'name': 'LI Qualifier', 'photos': ['static/b.png'] * 6}])
    assert 'css/pages/team-layouts/timeline.css' in body and 'data-timeline' in body
    spine = body[body.index('data-timeline'):body.index('</ol>', body.index('data-timeline'))]
    order = [spine.index(f'data-name="{name}"') for name in
             ('Build starts', 'Kickoff', 'LI Qualifier', 'Rebuild', 'Scrimmage')]
    assert order == sorted(order)
    assert 'data-when="2026-01-17"' in spine and 'Jan 17, 2026' in spine and 'Mepham HS' in spine
    assert 'Old Gym' not in spine
    assert spine.count('class="tl-photo"') == 5 and '+2' in spine  # four shown, the rest counted
    order = [body.index(marker) for marker in ('class="hero-image', 'data-timeline', 'Competition Awards', 'id="team"')]
    assert order == sorted(order)


def test_timeline_puts_goals_above_the_spine(client, db, setup):
    body = timeline_page(client, db, setup, goals=[{'name': 'Win States', 'progress': 50}],
                         journey=[{'date': '2025', 'title': 'Kickoff'}])
    assert body.index('Season Goals') < body.index('data-timeline') < body.index('Competition Awards')


def test_timeline_without_a_story_falls_back_to_classic(client, db, setup):
    body = timeline_page(client, db, setup)
    assert 'data-layout="timeline"' in body
    assert 'data-timeline' not in body and 'class="hero-image' in body
    assert body.count('Competition Awards') == 1


# --- 08 Magazine ------------------------------------------------------------

def magazine_page(client, db, setup, **fields):
    db['teams'].update_one({'_id': ObjectId(setup['new'])}, {'$set': {'layout': 'magazine', **fields}})
    return client.get('/team/77628L').data.decode()


def test_mosaic_takes_events_in_turn_and_trims_to_a_full_grid():
    team = {'events': [{'name': 'A', 'photos': ['a1', 'a2', 'a3', 'a4', 'a5']},
                       {'name': 'B', 'photos': ['b1', 'b2']},
                       {'name': '', 'photos': ['x']},  # nameless galleries are skipped
                       {'name': 'C', 'photos': ['c1']}]}
    photos, more = app_module.team_mosaic(team)
    assert [p for p, _ in photos] == ['a1', 'b1', 'c1', 'a2', 'b2', 'a3', 'a4']
    assert photos[2] == ('c1', 'C') and more == 1
    for count, shown in ((3, 0), (4, 4), (6, 5), (8, 7), (12, 9)):
        photos, more = app_module.team_mosaic({'events': [{'name': 'E', 'photos': ['p'] * count}]})
        assert (len(photos), more) == (shown, count - shown if shown else 0), count


def test_magazine_reads_like_a_feature(client, db, setup):
    body = magazine_page(client, db, setup, nickname='Gearheads', tagline='Built in the basement',
                         events=[{'name': 'States', 'photos': ['static/a.png'] * 6}])
    assert 'css/pages/team-layouts/magazine.css' in body
    assert 'class="mag-head"' in body and 'class="hero-image' not in body
    order = [body.index(marker) for marker in
             ('class="mag-head"', 'class="mag-quote', 'mag-mosaic--5', 'Competition Awards', 'id="team"',
              'teamcta-band')]
    assert order == sorted(order)
    quote = body[body.index('class="mag-quote'):body.index('</figure>', body.index('class="mag-quote'))]
    assert 'Built in the basement' in quote and 'Gearheads' in quote
    assert body.count('class="mag-tile"') == 5 and '>+1<' in body
    assert body.count('Competition Awards') == 1


def test_magazine_skips_the_mosaic_under_four_photos(client, db, setup):
    body = magazine_page(client, db, setup, events=[{'name': 'States', 'photos': ['static/a.png'] * 3}])
    assert 'class="mag-head"' in body and 'mag-mosaic' not in body
    assert 'Build. Code. Compete.' in body  # the quote falls back to the site tagline


# --- 09 Bento Dashboard -----------------------------------------------------

def bento_page(client, db, setup, **fields):
    db['teams'].update_one({'_id': ObjectId(setup['new'])}, {'$set': {'layout': 'bento', **fields}})
    return client.get('/team/77628L').data.decode()


def bento_of(body):
    return body[body.index('<section class="bento'):body.index('</section>', body.index('<section class="bento'))]


def test_bento_sums_up_the_season_from_stored_data(client, db, setup, monkeypatch):
    monkeypatch.delenv('ROBOTEVENTS_API_KEY', raising=False)
    monkeypatch.delenv('ROBOTEVENTS_TOKEN', raising=False)
    db['awards'].insert_many([
        {'team_number': '77628L', 'title': 'Excellence Award', 'count': 2, 'sort': 1},
        {'team_number': '77628L', 'title': 'Think Award', 'count': 1, 'sort': 2}])
    body = bento_page(client, db, setup, since=2019, worlds_appearances=2,
                      goals=[{'name': 'Win States', 'progress': 100}, {'name': 'Notebook', 'progress': 40}],
                      journey=[{'date': 'Sep', 'title': 'Kickoff'}, {'date': 'Jan', 'title': 'First win'}],
                      events=[{'name': 'States', 'photos': ['static/a.png']}])
    assert 'css/pages/team-layouts/bento.css' in body
    assert 'team-titlebar' in body and 'class="hero-image' not in body
    bento = bento_of(body)
    assert 'bento-feature--photo' in bento  # the robot photo leads; awards move into the cluster
    assert '>3</span>' in bento and 'Excellence Award &times;2' in bento
    assert 'stroke-dasharray="100 100"' in bento and 'stroke-dasharray="40 100"' in bento
    assert 'First win' in bento and 'Kickoff' not in bento  # only the latest milestone
    assert '2&times;' in bento and '2019' in bento
    assert 'data-bento-live' not in bento  # no RobotEvents key, no live tiles
    assert 'Season Goals</h2>' not in body  # the rings stand in for the bars
    order = [body.index(marker) for marker in ('<section class="bento', 'Competition Awards', 'id="team"')]
    assert order == sorted(order)
    assert body.count('Competition Awards') == 1


def test_bento_live_tiles_carry_the_live_url(client, db, setup, monkeypatch):
    monkeypatch.setenv('ROBOTEVENTS_API_KEY', 'x')
    db['awards'].insert_one({'team_number': '77628L', 'title': 'Think Award', 'count': 1, 'sort': 1})
    bento = bento_of(bento_page(client, db, setup, since=2019))
    assert 'bento-feature--awards' in bento  # no photo: the awards count is the feature
    assert 'data-bento-live="skills"' in bento and 'data-live-url="/api/team/77628L/live' in bento
    assert 'data-bento-live="latest"' in bento


def test_thin_bento_falls_back_to_classic(client, db, setup):
    body = bento_page(client, db, setup, since=2019)  # members + since: two tiles
    assert 'data-layout="bento"' in body
    assert 'class="hero-image' in body and 'class="bento' not in body
    assert body.count('Competition Awards') == 1


# --- 10 Compact Card --------------------------------------------------------

def compact_page(client, db, setup, **fields):
    db['teams'].update_one({'_id': ObjectId(setup['new'])}, {'$set': {'layout': 'compact', **fields}})
    return client.get('/team/77628L').data.decode()


def test_compact_fits_the_team_on_one_card(client, db, setup, monkeypatch):
    monkeypatch.setenv('ROBOTEVENTS_API_KEY', 'x')
    body = compact_page(client, db, setup, notebook_link='https://example.com/nb',
                        specs={'drive_train': 'X-Drive'}, stl_path='https://blob.example/robot.stl',
                        events=[{'name': 'States', 'photos': ['static/a.png']}],
                        members=[{'member_id': 'm2', 'name': 'Alice Ng', 'role': 'Captain'}])
    assert 'css/pages/team-layouts/compact.css' in body
    card = body[body.index('class="cc-card'):body.index('</article>')]
    order = [card.index(marker) for marker in ('Competition Awards', 'id="team"', 'class="cc-links"', 'X-Drive')]
    assert order == sorted(order)
    assert 'class="cc-chip"' in card and 'Alice Ng' in card and 'Captain' in card
    assert '/teams/V5RC/77628L' in card and 'https://example.com/nb' in card
    assert '?season=2024-25' in card and '?season=2025-26' not in card  # only the other seasons
    # Nothing live and no 3D viewer, even with a RobotEvents key and a model.
    for absent in ('data-live-url', 'id="results-section"', 'robot-viewer', 'team_event_photos', 'class="hero-image'):
        assert absent not in body, absent
    assert body.count('Competition Awards') == 1


def test_compact_single_season_team_links_only_to_robotevents(client, db, setup):
    db['teams'].delete_one({'_id': ObjectId(setup['old'])})
    card = compact_page(client, db, setup)
    card = card[card.index('class="cc-card'):card.index('</article>')]
    links = card[card.index('class="cc-links"'):card.index('</nav>')]
    assert links.count('<a ') == 1 and '/teams/V5RC/77628L' in links
    assert 'cc-specs' not in card


# --- saving -----------------------------------------------------------------

def test_member_picks_layout_for_one_season_only(client, db, setup, monkeypatch):
    monkeypatch.setattr(site_content, 'TEAM_LAYOUTS', EXTRA)
    login(client, 'alice', 'alice-password')
    resp = client.post(f"/api/team/{setup['new']}/field", json={'field': 'layout', 'value': 'spotlight'})
    assert resp.status_code == 200
    assert db['teams'].find_one({'_id': ObjectId(setup['new'])})['layout'] == 'spotlight'
    assert 'layout' not in db['teams'].find_one({'_id': ObjectId(setup['old'])})


def test_blank_layout_returns_to_site_default(client, db, setup):
    db['teams'].update_one({'_id': ObjectId(setup['new'])}, {'$set': {'layout': 'classic'}})
    login(client, 'alice', 'alice-password')
    resp = client.post(f"/api/team/{setup['new']}/field", json={'field': 'layout', 'value': ''})
    assert resp.status_code == 200
    assert 'layout' not in db['teams'].find_one({'_id': ObjectId(setup['new'])})


def test_unknown_layout_is_rejected(client, db, setup):
    login(client, 'alice', 'alice-password')
    resp = client.post(f"/api/team/{setup['new']}/field", json={'field': 'layout', 'value': 'nope'})
    assert resp.status_code == 400
    assert 'layout' not in db['teams'].find_one({'_id': ObjectId(setup['new'])})


def test_groups_cannot_pick_a_team_layout(client, db, setup):
    login(client, 'alice', 'alice-password')
    resp = client.post(f"/api/team/{setup['group']}/field", json={'field': 'layout', 'value': 'classic'})
    assert resp.status_code == 400


def test_non_member_cannot_pick_a_layout(client, db, setup):
    login(client, 'mallory', 'mallory-password')
    resp = client.post(f"/api/team/{setup['new']}/field", json={'field': 'layout', 'value': 'classic'})
    assert resp.status_code == 403


# --- pickers ----------------------------------------------------------------

def test_editor_shows_layout_picker(client, setup):
    login(client, 'alice', 'alice-password')
    body = client.get(f"/manage/team/{setup['new']}").data.decode()
    assert 'data-autosave="layout"' in body
    assert 'Classic Stack' in body


def test_editor_picker_loads_the_carousel(client, setup):
    # The radios stay in the page as the form; the carousel only enhances them.
    login(client, 'alice', 'alice-password')
    body = client.get(f"/manage/team/{setup['new']}").data.decode()
    assert 'class="layout-picker" role="radiogroup"' in body and 'data-carousel' in body
    for asset in ('css/circular-carousel.css', 'js/circular-carousel.js', 'js/layout-carousel.js'):
        assert asset in body, asset
    assert body.index('js/circular-carousel.js') < body.index('js/layout-carousel.js')


def test_group_editor_offers_only_group_layouts(client, setup):
    login(client, 'alice', 'alice-password')
    body = client.get(f"/manage/team/{setup['group']}").data.decode()
    assert 'data-autosave="layout"' in body
    assert 'value="yearbook"' in body and 'value="spotlight"' not in body


def test_site_default_accepts_only_listed_layouts():
    content = site_content.SECTIONS
    field = next(s for s in content if s.key == 'teams').by_key['layout']
    assert field.default == 'classic'
    assert set(field.choices) == set(site_content.TEAM_LAYOUTS)
