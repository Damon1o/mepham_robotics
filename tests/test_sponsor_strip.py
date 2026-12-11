"""Homepage "Sponsors & Partners" strip."""
from api import index


def test_strip_hidden_without_sponsors(client):
    assert 'sponsor-strip' not in client.get('/').get_data(as_text=True)


def test_strip_lists_each_sponsor_once_for_readers(client, db):
    db['sponsors'].insert_many([
        {'name': 'Acme Machining', 'level': 'Gold', 'website': 'https://acme.example'},
        {'name': 'Youth Tech', 'level': 'Partner'},
    ])
    html = client.get('/').get_data(as_text=True)
    assert 'Sponsors &amp; Partners' in html
    # Two sponsors repeat to twelve a half, twenty-four in all; only the first two are read out.
    assert html.count('class="sponsor-chip"') == 24
    assert html.count('class="sponsor-chip" aria-hidden="true"') == 22
    # The repeats' links are out of the tab order; the sponsor without a site has no link.
    assert html.count('href="https://acme.example"') == 12
    assert html.count('href="https://acme.example" target="_blank" rel="noopener" class="sponsor-chip-card" tabindex="-1"') == 11
    assert html.index('Acme Machining') < html.index('Youth Tech')


def test_strip_switch_turns_it_off(client, db, monkeypatch):
    db['sponsors'].insert_one({'name': 'Acme Machining', 'level': 'Gold'})
    real = index.site

    def site():
        content = real()
        content.home.show_sponsors = False
        return content
    monkeypatch.setattr(index, 'site', site)
    assert 'sponsor-strip' not in client.get('/').get_data(as_text=True)


def test_partner_is_a_level_and_reads_plainly_on_donate(client, db):
    assert 'Partner' in index.SPONSOR_TIERS
    db['sponsors'].insert_one({'name': 'Youth Tech', 'level': 'Partner'})
    donate = client.get('/donate').get_data(as_text=True)
    assert '>Partner</p>' in donate
    assert 'Partner Sponsor' not in donate
