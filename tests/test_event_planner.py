"""The admin Events tab's one planner and merged agenda: every kind is made and listed in one place."""
import datetime

import pytest

import api.index as app_module

NOW = datetime.datetime(2026, 10, 15, 12, 0)
SOON = datetime.datetime(2026, 10, 24, 9, 0)


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(app_module, 'club_now', lambda: NOW)


def login(client, make_user, username, role):
    make_user(username=username, password=f'{username}-password', email=f'{username}@example.com', role=role)
    client.post('/login', data={'username': username, 'password': f'{username}-password'})


def plan(client, kind, **form):
    data = {'kind': kind, 'name': 'Thing', 'location': 'Gym', 'date': SOON.strftime('%Y-%m-%dT%H:%M'),
            'details': ''}
    data.update(form)
    return client.post('/admin/add-event', data=data)


def fundraisers(db):
    doc = db['site_metadata'].find_one({'_id': app_module.SITE_CONTENT_ID}) or {}
    return ((doc.get('values') or {}).get('fundraisers') or {}).get('entries') or []


@pytest.mark.parametrize('kind', ['competition', 'scrimmage', 'outreach', 'club'])
def test_calendar_kinds_become_events(client, make_user, db, clock, kind):
    login(client, make_user, 'ed', 'editor')
    plan(client, kind, name='Regionals', link='https://www.robotevents.com/x')
    event = db['competitions'].find_one({'name': 'Regionals'})
    assert event['kind'] == kind and event['date'] == SOON and event['link'] == 'https://www.robotevents.com/x'
    assert db['signup_sheets'].count_documents({}) == 0


def test_bake_sale_gets_its_sheet_on_the_same_row(client, make_user, db, clock):
    login(client, make_user, 'ed', 'editor')
    plan(client, 'bake_sale', name='Halloween bake sale')
    event = db['competitions'].find_one({'kind': 'bake_sale'})
    sheet = db['signup_sheets'].find_one({'event_id': str(event['_id'])})
    assert sheet
    page = client.get('/admin').get_data(as_text=True)
    # The sheet rides on the event's row instead of a second row of its own.
    assert f'data-sheet-id="{sheet["_id"]}"' not in page
    row = page[page.index(f'data-event-id="{event["_id"]}"'):]
    row = row[:row.find('agenda-item', 1) if 'agenda-item' in row[1:] else len(row)]
    assert 'class="agenda-sheet"' in row and 'Baker' in row and 'Seller' in row


def test_volunteering_makes_a_hub_sheet(client, make_user, db, clock):
    login(client, make_user, 'ed', 'editor')
    plan(client, 'volunteer', name='Robot demo helpers', link='https://ignored.example')
    sheet = db['signup_sheets'].find_one({'title': 'Robot demo helpers'})
    assert [r['key'] for r in sheet['roles']] == ['volunteer']
    assert db['competitions'].count_documents({}) == 0
    assert f'data-sheet-id="{sheet["_id"]}"' in client.get('/admin').get_data(as_text=True)


def test_fundraiser_goes_to_the_site_list(client, make_user, db, clock):
    login(client, make_user, 'ad', 'admin')
    plan(client, 'fundraiser', name='Spring car wash', ends='2026-10-24T15:00', goal='1,500',
         details='Every dollar buys parts.')
    [entry] = fundraisers(db)
    assert (entry['name'], entry['starts'], entry['ends'], entry['goal']) == (
        'Spring car wash', '2026-10-24T09:00', '2026-10-24T15:00', 1500)
    assert entry['description'] == 'Every dollar buys parts.'
    page = client.get('/admin').get_data(as_text=True)
    assert 'fund-item' in page and 'Spring car wash' in page and 'data-action="edit-fundraiser"' in page
    assert 'Spring car wash' in client.get('/donate').get_data(as_text=True)


def test_fundraiser_mistakes_are_explained(client, make_user, db, clock):
    login(client, make_user, 'ad', 'admin')
    client.post('/admin/add-event', data={'kind': 'fundraiser', 'name': 'X', 'date': '2026-10-24T09:00', 'goal': 'lots'})
    client.post('/admin/add-event', data={'kind': 'fundraiser', 'name': 'Y', 'date': '2026-10-24T09:00',
                                          'ends': '2026-10-20T09:00'})
    assert fundraisers(db) == []
    with client.session_transaction() as s:
        messages = [m for _cat, m in s.get('_flashes', [])]
    assert any('whole number of dollars' in m for m in messages)
    assert any('end must come after' in m and 'Entry' not in m for m in messages)


def test_agenda_merges_every_kind_by_date(client, make_user, db, clock):
    login(client, make_user, 'ad', 'admin')
    plan(client, 'outreach', name='Library day', date='2026-11-02T10:00')
    plan(client, 'volunteer', name='Cleanup crew', date='2026-10-20T10:00')
    plan(client, 'fundraiser', name='Car wash', date='2026-10-28T10:00')
    page = client.get('/admin').get_data(as_text=True)
    agenda = page[page.index('class="data-list list-events agenda"'):]
    assert agenda.index('Cleanup crew') < agenda.index('Car wash') < agenda.index('Library day')
    assert agenda.index('October 2026') < agenda.index('Cleanup crew')
    assert agenda.index('November 2026') < agenda.index('Library day')
    for kind in ('outreach', 'volunteer', 'fundraiser'):
        assert f'data-agenda-kind="{kind}"' in page


def test_editors_can_plan_fundraisers(client, make_user, db, clock):
    login(client, make_user, 'ed', 'editor')
    plan(client, 'fundraiser', name='Raffle')
    assert [e['name'] for e in fundraisers(db)] == ['Raffle']


def test_members_cannot_plan(client, make_user, db, clock):
    login(client, make_user, 'mo', 'member')
    assert plan(client, 'competition').status_code == 302
    assert db['competitions'].count_documents({}) == 0


def test_bad_kind_is_refused(client, make_user, db, clock):
    login(client, make_user, 'ed', 'editor')
    plan(client, 'party')
    assert db['competitions'].count_documents({}) == 0


# --- Bake sales for a fundraiser, and the hub's one list of everything --------------------

def test_bake_sale_can_raise_money_for_a_fundraiser(client, make_user, db, clock):
    login(client, make_user, 'ad', 'admin')
    plan(client, 'fundraiser', name='Worlds trip', date='2026-10-20T09:00', ends='2026-11-30T17:00', goal='5000')
    plan(client, 'bake_sale', name='Halloween bake sale', fundraiser='Worlds trip')
    event = db['competitions'].find_one({'kind': 'bake_sale'})
    assert event['fundraiser'] == 'Worlds trip'
    page = client.get('/admin').get_data(as_text=True)
    assert 'Bake sales for it: Halloween bake sale' in page
    # Only fundraisers on the list can be picked; clearing it unlinks.
    url = f"/admin/api/events/{event['_id']}"
    assert client.post(url, json={'field': 'fundraiser', 'value': 'Made up'}).status_code == 400
    assert client.post(url, json={'field': 'fundraiser', 'value': ''}).status_code == 200
    assert db['competitions'].find_one({'_id': event['_id']})['fundraiser'] == ''


def test_unknown_fundraiser_is_refused_when_planning(client, make_user, db, clock):
    login(client, make_user, 'ad', 'admin')
    plan(client, 'bake_sale', name='Bake sale', fundraiser='Nope')
    assert db['competitions'].count_documents({}) == 0


def test_hub_events_include_fundraisers_and_sheets(client, make_user, db, clock):
    login(client, make_user, 'ad', 'admin')
    plan(client, 'fundraiser', name='Worlds trip', date='2026-10-20T09:00', ends='2026-11-30T17:00', goal='5000')
    plan(client, 'bake_sale', name='Halloween bake sale', fundraiser='Worlds trip', date='2026-10-31T09:00')
    plan(client, 'volunteer', name='Robot demo helpers', date='2026-10-22T10:00')
    hub = client.get('/resources').get_data(as_text=True)
    events_part = hub[hub.index('Sign up for events'):hub.index('Bake sales & volunteering')]
    for name in ('Worlds trip', 'Halloween bake sale', 'Robot demo helpers'):
        assert name in events_part, name
    import re
    cards = re.findall(r'<h3><a href="[^"]*">([^<]+)</a></h3>', events_part)
    assert cards == ['Worlds trip', 'Robot demo helpers', 'Halloween bake sale']
    assert 'Raises money for Worlds trip' in events_part and '$0</strong> of $5,000 raised' in events_part
    # The sign-up sheets below turn like the events.
    sheets_part = hub[hub.index('Bake sales & volunteering'):]
    assert 'hub-carousel--sheets' in sheets_part
