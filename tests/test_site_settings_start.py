"""Site settings: grouped menu, the Start here page, and settings tucked behind their switch."""
import pytest

from api import site_content


@pytest.fixture
def admin(client, make_user):
    make_user(username='root', password='root-password', email='root@example.com', role='admin')
    client.post('/login', data={'username': 'root', 'password': 'root-password'})
    return client


def test_every_section_is_in_exactly_one_group():
    keys = [key for _title, _note, keys in site_content.SECTION_GROUPS for key in keys]
    assert sorted(keys) == sorted(site_content.SECTION_MAP) and len(keys) == len(set(keys))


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


def test_editor_opens_on_start_here(admin):
    page = admin.get('/admin/site').get_data(as_text=True)
    assert page.index('id="start"') < page.index('id="general"')
    assert 'href="#announcement.enabled"' in page
    for title, _note, _keys in site_content.SECTION_GROUPS:
        assert f'<p class="settings-nav-group" aria-hidden="true">{title}</p>'.replace('&', '&amp;') in page
    assert 'data-key="announcement.text" data-kind="rich" data-needs="announcement.enabled"' in page
