"""Site settings a page at a time: every setting on exactly one page, in page order, the
page list it opens on, settings tucked behind their switch, and the live preview."""
import pytest

from api import site_content


@pytest.fixture
def admin(client, make_user):
    make_user(username='root', password='root-password', email='root@example.com', role='admin')
    client.post('/login', data={'username': 'root', 'password': 'root-password'})
    return client


def test_every_setting_is_on_exactly_one_page():
    every = [f'{s.key}.{f.key}' for s in site_content.SECTIONS for f in s.fields]
    on_pages = [key for page in site_content.PAGES for key in page.keys()]
    assert sorted(on_pages) == sorted(every)
    assert site_content.PAGE_OF['gallery.photos'] == 'home'
    assert site_content.PAGE_OF['fundraisers.history_heading'] == 'donate'


def test_every_page_is_in_exactly_one_group():
    keys = [key for _title, _note, keys in site_content.PAGE_GROUPS for key in keys]
    assert sorted(keys) == sorted(site_content.PAGE_MAP) and len(keys) == len(set(keys))


def test_homepage_blocks_follow_the_page():
    titles = [b.title for b in site_content.PAGE_MAP['home'].blocks]
    assert titles == ['Top of the page', 'Live match results', 'Countdown & events', 'Match scores', 'Teams', 'The lab',
                      'Club numbers', 'Latest from the club', 'Fundraisers', 'Photo gallery', 'Sponsors & partners',
                      'Donation band', 'Search & sharing']


# Parts a page only draws when there is something in them (no data in the test database).
SOMETIMES = {'Live match results', 'Fundraisers', 'Latest from the club', 'Past fundraisers', 'Where the money goes',
             'Your impact', 'Headline honors', 'Awards by team', 'Live results', 'Photo gallery', 'Club numbers',
             'Competition log', 'Sponsors & partners', 'Teams'}


@pytest.mark.parametrize('key,path', [('home', '/'), ('about', '/about'), ('achievements', '/achievements'),
                                      ('events', '/events'), ('donate', '/donate'), ('contact', '/contact')])
def test_block_targets_are_on_their_pages(admin, key, path):
    """Each block's preview target is on the page it previews, so the preview can scroll to it."""
    html = admin.get(path).get_data(as_text=True)
    for block in site_content.PAGE_MAP[key].blocks:
        if not block.find or block.find == 'top' or block.title in SOMETIMES:
            continue
        find = block.find
        needle = f'id="{find[1:]}"' if find.startswith('#') else find[1:]
        assert needle in html, (block.title, find)


def test_common_jobs_point_at_real_settings():
    for _icon, _label, key in site_content.COMMON_JOBS:
        assert site_content.field_for(key)[1], key


def test_settings_under_a_switch_depend_on_it():
    depends = site_content.DEPENDS
    assert depends['announcement.text'] == 'announcement.enabled'
    assert depends['home.gallery_heading'] == 'home.show_gallery'
    assert depends['teams.matches_compact'] == 'teams.show_matches'
    # A switch never depends on itself, and the exceptions stay visible.
    assert 'home.show_gallery' not in depends
    for key in site_content.NOT_DEPENDENT:
        assert key not in depends
    for child, parent in depends.items():
        section, field = site_content.field_for(parent)
        assert field.kind == 'toggle' and child.split('.')[0] == section.key


def test_editor_opens_on_the_page_list(admin):
    page = admin.get('/admin/site').get_data(as_text=True)
    assert page.index('id="start"') < page.index('id="home"')
    assert 'href="#announcement.enabled"' in page
    for title, _note, _keys in site_content.PAGE_GROUPS:
        assert f'<p class="settings-nav-group" aria-hidden="true">{title}</p>' in page
    assert 'data-key="announcement.text" data-kind="rich" data-needs="announcement.enabled"' in page
    # A page lists its parts, and each part knows where it is on the page.
    assert 'href="#home-3" data-block-link>Countdown &amp; events</a>' in page
    assert 'id="home-3" data-find=".season"' in page


def test_pages_carry_their_preview(admin):
    page = admin.get('/admin/site').get_data(as_text=True)
    assert 'id="about" aria-labelledby="h-about" data-preview="/about?preview=1"' in page
    assert 'data-preview-frame' in page
    # Member pages have no single page to show.
    assert 'id="people" aria-labelledby="h-people">' in page


def test_only_admin_previews_may_be_framed(client, admin):
    framed = admin.get('/about?preview=1')
    assert framed.headers['X-Frame-Options'] == 'SAMEORIGIN'
    assert "frame-ancestors 'self'" in framed.headers['Content-Security-Policy']
    plain = admin.get('/about')
    assert plain.headers['X-Frame-Options'] == 'DENY'
    assert "frame-ancestors 'none'" in plain.headers['Content-Security-Policy']
    admin.post('/logout')
    visitor = client.get('/about?preview=1')
    assert visitor.headers['X-Frame-Options'] == 'DENY'
    assert "frame-ancestors 'none'" in visitor.headers['Content-Security-Policy']
