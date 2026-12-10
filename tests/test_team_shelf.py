"""The homepage bookshelf: a book for every robot team of every season."""
import pathlib


ROOT = pathlib.Path(__file__).resolve().parent.parent


def add_teams(db):
    db['teams'].insert_many([
        {'team_number': '77628A', 'season': '2025-26', 'nickname': 'Hydra'},
        {'team_number': '77628A', 'season': '2024-25', 'nickname': 'Kraken'},
        {'team_number': '77628B', 'season': '2024-25'},
        {'team_number': '77699Z', 'season': '2024-25', 'hidden': True},
        {'kind': 'group', 'team_number': 'media', 'title': 'Media', 'season': '2025-26'},
    ])


def shelf_html(client):
    page = client.get('/').get_data(as_text=True)
    assert 'class="team-shelf"' in page
    return page.split('class="team-shelf"', 1)[1].split('</section>', 1)[0]


def test_every_season_of_every_robot_team_gets_a_book(client, db):
    add_teams(db)
    shelf = shelf_html(client)
    assert shelf.count('class="shelf-book ') == 3
    # Newest season first, each book linking to its own season's team page.
    assert shelf.index('href="/team/77628A?season=2025-26"') < shelf.index('href="/team/77628A?season=2024-25"')
    assert '<span class="shelf-number">77628B</span>' in shelf and '<span class="shelf-year">2024</span>' in shelf
    assert 'aria-label="77628A Kraken, 2024–25 season"' in shelf
    # Hidden teams and groups stay off the shelf.
    assert '77699Z' not in shelf and 'media' not in shelf


def test_the_shelf_sits_between_the_numbers_and_the_gallery(client, db):
    add_teams(db)
    page = client.get('/').get_data(as_text=True)
    assert page.index('class="voyage"') < page.index('class="team-shelf"') < page.index('photo-carousel-section')
    assert 'js/shelf.js' in page


def test_the_shelf_can_be_switched_off(client, db, make_user):
    add_teams(db)
    make_user(username='root', password='root-password', email='root@example.com', role='admin')
    client.post('/login', data={'username': 'root', 'password': 'root-password'})
    assert client.post('/admin/api/site', json={'key': 'home.show_shelf', 'value': False}).status_code == 200
    page = client.get('/').get_data(as_text=True)
    assert 'class="team-shelf"' not in page and 'js/shelf.js' not in page


def test_no_shelf_without_teams(client, db):
    db['teams'].delete_many({})
    assert 'class="team-shelf"' not in client.get('/').get_data(as_text=True)


def test_the_turning_shelf_respects_reduced_motion():
    script = (ROOT / 'static' / 'js' / 'shelf.js').read_text(encoding='utf-8')
    assert 'prefers-reduced-motion: reduce' in script and "'data-motion') === 'reduce'" in script
