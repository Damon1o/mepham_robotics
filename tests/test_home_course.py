"""The homepage season course, team row and lab band."""
import datetime

from api import index as app_module


def ago(days):
    return app_module.club_now() - datetime.timedelta(days=days)


def course(db):
    now = app_module.club_now()
    return app_module.season_course(app_module.next_competition(now), now)


def test_course_runs_from_the_last_competition_to_the_next_events(client, db):
    db['competitions'].insert_many([
        {'name': 'Older', 'kind': 'competition', 'date': ago(40)},
        {'name': 'Last', 'kind': 'competition', 'date': ago(10)},
        {'name': 'Library Day', 'kind': 'outreach', 'date': ago(-10)},
        {'name': 'Next', 'kind': 'competition', 'date': ago(-20)}])
    line = course(db)
    assert [s['name'] for s in line['stops']] == ['Last', 'Library Day', 'Next']
    assert line['selected'] == 2                      # the competition, not the library visit
    assert 0.49 < line['progress'] < 0.51
    page = client.get('/').get_data(as_text=True)
    assert page.count('class="leg"') == 3 and 'Finished' in page and 'data-dock-clock' in page


def test_next_competition_is_a_stop_however_far_off(db):
    db['competitions'].insert_many(
        [{'name': f'Outreach {n}', 'kind': 'outreach', 'date': ago(-n)} for n in range(1, 8)]
        + [{'name': 'Far', 'kind': 'competition', 'date': ago(-60)}])
    line = course(db)
    assert len(line['stops']) == app_module.COURSE_UPCOMING
    assert line['stops'][line['selected']]['name'] == 'Far'


def test_empty_calendar_shows_the_message(client, db):
    assert course(db) == {'stops': [], 'progress': 0, 'selected': 0}
    page = client.get('/').get_data(as_text=True)
    assert 'Nothing on the calendar yet.' in page and 'data-dock-clock' not in page


def test_only_past_events_still_say_nothing_is_coming(client, db):
    db['competitions'].insert_one({'name': 'Last', 'kind': 'competition', 'date': ago(10)})
    line = course(db)
    assert (line['selected'], line['progress']) == (0, 1)
    assert 'Nothing on the calendar yet.' in client.get('/').get_data(as_text=True)


def test_team_row_is_this_season_without_groups_or_hidden_teams(client, db):
    db['teams'].insert_many([
        {'team_number': '1A', 'season': '2026-27', 'nickname': 'Arctic'},
        {'team_number': '1B', 'season': '2025-26'},
        {'team_number': '1C', 'season': '2026-27', 'hidden': True},
        {'kind': 'group', 'team_number': 'media', 'title': 'Media', 'season': '2026-27'}])
    with app_module.app.test_request_context('/'):
        assert [t['team_number'] for t in app_module.season_teams()] == ['1A']
    page = client.get('/').get_data(as_text=True)
    assert '>1A robot</div>' in page and '>1B robot</div>' not in page   # a labelled blank until there is a photo


def test_new_sections_can_be_switched_off(client, db):
    db['teams'].insert_one({'team_number': '1A', 'season': '2026-27'})
    page = client.get('/').get_data(as_text=True)
    assert 'data-scores ' in page and 'id="lab"' in page and 'crew-row' in page
    db['site_metadata'].insert_one({'_id': app_module.SITE_CONTENT_ID, 'values': {'home': {
        'show_scores': False, 'show_teams': False, 'show_lab': False}}})
    page = client.get('/').get_data(as_text=True)
    assert 'data-scores ' not in page and 'id="lab"' not in page and 'crew-row' not in page
