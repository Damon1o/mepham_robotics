"""Scouting report on team pages and the skills leaderboard in the Member Hub."""
import datetime

import pytest

from api import robotevents as re


def envelope(rows):
    return {'meta': {'total': len(rows)}, 'data': rows}


def match(red, blue, red_score, blue_score, round_no=2):
    def side(color, teams, score):
        return {'color': color, 'score': score, 'teams': [{'team': {'name': t}, 'sitting': False} for t in teams]}
    return {'round': round_no, 'scored': True,
            'alliances': [side('red', red, red_score), side('blue', blue, blue_score)]}


# --- OPR / DPR / CCWM ---------------------------------------------------------------------

# Four teams whose true contributions are A=30, B=20, C=10, D=0 and who
# concede nothing of their own: every alliance score is the sum of its teams.
TRUE_OPR = {'A': 30, 'B': 20, 'C': 10, 'D': 0}
PAIRINGS = [(('A', 'B'), ('C', 'D')), (('A', 'C'), ('B', 'D')), (('A', 'D'), ('B', 'C'))]


def fair_matches():
    return [match(red, blue, sum(TRUE_OPR[t] for t in red), sum(TRUE_OPR[t] for t in blue))
            for red, blue in PAIRINGS]


def test_opr_recovers_each_teams_contribution():
    ratings = re.event_ratings(fair_matches())
    for team, value in TRUE_OPR.items():
        assert ratings[team]['opr'] == pytest.approx(value, abs=0.1)


def test_dpr_is_what_opponents_score_and_ccwm_is_the_difference():
    ratings = re.event_ratings(fair_matches())
    # A's opponents across its three matches are every other pairing: 30, 20, 10.
    for team, r in ratings.items():
        assert r['ccwm'] == pytest.approx(r['opr'] - r['dpr'], abs=0.11)
    assert ratings['A']['ccwm'] > ratings['D']['ccwm']


def test_only_played_qualification_matches_count():
    rows = fair_matches() + [
        match(('A', 'B'), ('C', 'D'), 500, 0, round_no=5),   # a final: left out
        match(('A', 'B'), ('C', 'D'), 400, 0, round_no=1),   # practice: left out
        {**match(('A', 'B'), ('C', 'D'), 0, 0), 'scored': False},  # not played yet
    ]
    ratings = re.event_ratings(rows)
    assert ratings['A']['opr'] == pytest.approx(30, abs=0.1)


def test_sitting_teams_are_not_rated_for_that_match():
    rows = fair_matches()
    rows[0]['alliances'][0]['teams'].append({'team': {'name': 'Z'}, 'sitting': True})
    assert 'Z' not in re.event_ratings(rows)


def test_no_matches_no_ratings():
    assert re.event_ratings([]) == {}


def test_teams_that_always_play_together_still_get_a_rating():
    # Never apart, so their split is unknowable; the fit must still answer.
    ratings = re.event_ratings([match(('A', 'B'), ('C', 'D'), 40, 20), match(('A', 'B'), ('C', 'D'), 50, 30)])
    assert ratings['A']['opr'] + ratings['B']['opr'] == pytest.approx(45, abs=0.2)


# --- The team page's scouting route --------------------------------------------------------

@pytest.fixture
def team(db):
    db['teams'].insert_one({'team_number': 'A', 'season': '2025-26'})


@pytest.fixture
def upstream(monkeypatch):
    responses = {}
    monkeypatch.setattr(re, '_fetch', lambda path, params: responses.get(path))
    return responses


def seed(responses):
    responses['/seasons'] = envelope([{'id': 197, 'name': 'VEX V5 Robotics Competition 2025-2026: Push Back'}])
    responses['/teams'] = envelope([{'id': 7, 'number': 'A'}])
    responses['/teams/7/events'] = envelope([{'id': 11, 'name': 'States', 'start': '2026-03-01'}])
    responses['/teams/7/rankings'] = envelope([
        {'event': {'id': 11, 'name': 'States'}, 'division': {'id': 1, 'name': 'Division 1'},
         'rank': 2, 'wins': 3, 'losses': 0, 'ties': 0, 'wp': 6, 'ap': 2, 'sp': 45, 'high_score': 50},
    ])
    responses['/events/11/divisions/1/matches'] = envelope(fair_matches())


def test_scouting_needs_a_token(client, team):
    assert client.get('/api/team/A/scouting').status_code == 204


def test_scouting_report(client, team, upstream, monkeypatch):
    monkeypatch.setenv('ROBOTEVENTS_API_KEY', 'test-token')
    seed(upstream)

    body = client.get('/api/team/A/scouting').get_json()

    event = body['events'][0]
    assert event['name'] == 'States'
    assert (event['rank'], event['wp'], event['ap'], event['sp']) == (2, 6, 2, 45)
    assert event['opr'] == pytest.approx(30, abs=0.1)
    assert event['opr_place'] == 1 and event['teams'] == 4
    assert body['summary']['wins'] == 3 and body['summary']['win_rate'] == 100
    assert body['summary']['best_opr'] == pytest.approx(30, abs=0.1)


def test_scouting_without_rankings_is_empty(client, team, upstream, monkeypatch):
    monkeypatch.setenv('ROBOTEVENTS_API_KEY', 'test-token')
    seed(upstream)
    upstream['/teams/7/rankings'] = envelope([])
    assert client.get('/api/team/A/scouting').status_code == 204


def test_team_page_has_the_scouting_section_only_with_a_token(client, team, monkeypatch):
    assert 'data-scout-url' not in client.get('/team/A').get_data(as_text=True)
    monkeypatch.setenv('ROBOTEVENTS_API_KEY', 'test-token')
    page = client.get('/team/A').get_data(as_text=True)
    assert 'data-scout-url' in page and 'js/scouting.js' in page


# --- Skills leaderboard ---------------------------------------------------------------------

@pytest.fixture
def member(client, make_user):
    make_user(username='alice', password='alice-password', role='member')
    client.post('/login', data={'username': 'alice', 'password': 'alice-password'})
    return client


FEED = [
    {'rank': 1, 'team': {'team': '1A', 'teamName': 'Ace', 'organization': 'North High', 'eventRegion': 'Ohio',
                         'country': 'United States'},
     'scores': {'score': 300, 'programming': 140, 'driver': 160}},
    {'rank': 2, 'team': {'team': '77628A', 'teamName': 'Pirates', 'organization': 'Mepham', 'region': 'New York',
                         'country': 'United States'},
     'scores': {'score': 250, 'programming': 100, 'driver': 150}},
    {'rank': 3, 'team': {}, 'scores': {}},  # malformed: dropped
]


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body


@pytest.fixture
def feed(monkeypatch):
    calls = []

    def fake_get(url, params=None, **kwargs):
        calls.append((url, params))
        return calls_result[0]
    calls_result = [FakeResponse(200, FEED)]
    monkeypatch.setattr(re.requests, 'get', fake_get)
    return calls, calls_result


def test_leaderboard_slims_and_caches_the_feed(db, feed):
    calls, _ = feed
    board = re.skills_leaderboard(db, 204, 'High School')
    assert board['rows'] == [
        [1, '1A', 'Ace', 'North High', 'Ohio', 'United States', 300, 140, 160],
        [2, '77628A', 'Pirates', 'Mepham', 'New York', 'United States', 250, 100, 150],
    ]
    assert calls[0][0].endswith('/api/seasons/204/skills')
    assert calls[0][1]['grade_level'] == 'High School'
    re.skills_leaderboard(db, 204, 'High School')
    assert len(calls) == 1  # second read came from the cache


def test_leaderboard_serves_the_old_copy_when_robotevents_fails(db, feed):
    calls, result = feed
    re.skills_leaderboard(db, 204, 'High School')
    db['re_cache'].update_one({'_id': 'skills-board?season=204&grade=High School'},
                              {'$set': {'fetched_at': datetime.datetime(2020, 1, 1)}})
    result[0] = FakeResponse(503, None)
    board = re.skills_leaderboard(db, 204, 'High School')
    assert board['stale'] is True and len(board['rows']) == 2


def test_leaderboard_with_nothing_cached_and_no_answer(db, feed):
    _, result = feed
    result[0] = FakeResponse(500, None)
    assert re.skills_leaderboard(db, 204, 'High School') is None


def test_seasons_without_a_token_come_from_the_known_list():
    seasons = re.leaderboard_seasons(None)
    assert seasons and all(s['id'] for s in seasons)
    years = [int(s['label'][:4]) for s in seasons]
    assert years == sorted(years, reverse=True)


def test_leaderboard_page_is_for_members(client):
    assert client.get('/resources/skills').status_code in (302, 401, 403)


def test_leaderboard_page_marks_our_teams(member, db):
    db['teams'].insert_one({'team_number': '77628A', 'season': '2026-27'})
    page = member.get('/resources/skills').get_data(as_text=True)
    assert 'Skills Leaderboard' in page and 'js/skills-board.js' in page
    assert '"77628A": "77628A"' in page


def test_hub_links_to_the_leaderboard(member):
    assert '/resources/skills' in member.get('/resources').get_data(as_text=True)


def test_leaderboard_api_checks_its_inputs(member):
    assert member.get('/api/skills-leaderboard?season=1&grade=High School').status_code == 400
    season = re.leaderboard_seasons(None)[0]['id']
    assert member.get(f'/api/skills-leaderboard?season={season}&grade=College').status_code == 400


def test_leaderboard_api(member, feed):
    season = re.leaderboard_seasons(None)[0]['id']
    body = member.get(f'/api/skills-leaderboard?season={season}&grade=Middle School').get_json()
    assert body['rows'][0][1] == '1A'
