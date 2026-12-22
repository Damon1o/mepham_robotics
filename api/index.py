import os
import json
import re
import datetime
import urllib.parse
import hashlib
import hmac
import time
import threading
import csv
from io import StringIO
import math
import secrets
import string
import logging
from functools import wraps
from bson import ObjectId
import bcrypt
from dotenv import load_dotenv
from flask import Flask, has_request_context, render_template, request, redirect, url_for, session, flash, jsonify, Response, abort, g, send_from_directory
from werkzeug.exceptions import HTTPException
from werkzeug.utils import secure_filename
from markupsafe import Markup
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError
import requests

try:  # package import on Vercel, flat import when run from the api/ directory
    from api import devices, discord_bot, events, guide, people, robotevents, sheets, site_content, totp
except ImportError:  # pragma: no cover
    import devices
    import discord_bot
    import events
    import guide
    import people
    import robotevents
    import sheets
    import site_content
    import totp

load_dotenv()

logger = logging.getLogger(__name__)

# Vercel Blob configuration
BLOB_READ_WRITE_TOKEN = os.getenv('BLOB_READ_WRITE_TOKEN')
BLOB_BASE_URL = 'https://blob.vercel-storage.com'
# Blob calls run inside a request; a stalled store should fail fast, not hang
# the function until the platform kills it.
BLOB_TIMEOUT_SECONDS = (5, 30)
BLOB_CONTENT_TYPES = {'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'gif': 'image/gif',
                      'webp': 'image/webp', 'stl': 'model/stl'}

def upload_to_vercel_blob(file, filename=None):
    """Upload a file to Vercel Blob storage"""
    if not BLOB_READ_WRITE_TOKEN:
        raise ValueError("BLOB_READ_WRITE_TOKEN environment variable is not set")

    if filename is None:
        filename = secure_filename(file.filename)

    # The type comes from the vetted extension, never the browser's Content-Type
    # header: a member could otherwise store a ".png" that Blob serves as HTML.
    content_type = BLOB_CONTENT_TYPES.get(file_extension(filename), 'application/octet-stream')

    # Read file data
    file_data = file.read()

    # Upload to Vercel Blob using PUT request
    # Format: PUT https://blob.vercel-storage.com/{filename}
    headers = {
        'Authorization': f'Bearer {BLOB_READ_WRITE_TOKEN}',
        'Content-Type': content_type,
    }

    response = requests.put(
        f'{BLOB_BASE_URL}/{filename}',
        headers=headers,
        data=file_data,
        timeout=BLOB_TIMEOUT_SECONDS,
    )

    if response.status_code == 200:
        result = response.json()
        return result.get('url')
    else:
        # The response body is logged, not raised: it lands in an admin flash
        # message otherwise, and Blob error bodies can echo request details.
        logger.error('Vercel Blob upload failed: %s %s', response.status_code, response.text[:500])
        raise RuntimeError(f'Blob upload failed with status {response.status_code}')

def delete_from_vercel_blob(url):
    """Delete a file from Vercel Blob storage"""
    if not BLOB_READ_WRITE_TOKEN:
        raise ValueError("BLOB_READ_WRITE_TOKEN environment variable is not set")

    # Extract blob ID from URL
    # Vercel Blob URLs are like: https://<bucket>.public.blob.vercel-storage.com/<filename>-<random>
    # We need to extract the full blob ID (filename with random suffix)
    blob_id = url.split('/')[-1]

    headers = {
        'Authorization': f'Bearer {BLOB_READ_WRITE_TOKEN}',
    }

    # Delete from Vercel Blob using DELETE request
    response = requests.delete(
        f'{BLOB_BASE_URL}/{blob_id}',
        headers=headers,
        timeout=BLOB_TIMEOUT_SECONDS,
    )

    if response.status_code != 200:
        logger.warning('Failed to delete blob %s: %s %s', url, response.status_code, response.text[:500])

# Resolve absolute paths so Vercel can find templates/static regardless of working directory
_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
app = Flask(__name__,
            template_folder=os.path.join(_root, 'templates'),
            static_folder=os.path.join(_root, 'static'))
_secret_key = os.getenv('SECRET_KEY')
if not _secret_key:
    if os.getenv('VERCEL'):
        raise RuntimeError(
            'SECRET_KEY environment variable is not set. Refusing to start on Vercel '
            'with the insecure dev fallback key.'
        )
    _secret_key = 'dev-fallback-key'
app.secret_key = _secret_key
if os.getenv('VERCEL') and not os.getenv('MONGO_URI'):
    # Fail the deploy loudly instead of returning a 500 from every request.
    raise RuntimeError('MONGO_URI environment variable is not set.')
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=bool(os.getenv('VERCEL')),
    PERMANENT_SESSION_LIFETIME=datetime.timedelta(days=30),
)
# Refuse oversized request bodies before they are buffered into memory.
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
app.config['MAX_CONTENT_LENGTH'] = MAX_UPLOAD_BYTES
# Event times and the meeting schedule are club wall-clock time.
CLUB_TIMEZONE = os.getenv('CLUB_TIMEZONE', 'America/New_York')

@app.template_filter('collapse_ws')
def collapse_whitespace(value):
    """Collapse newlines/indentation from wrapped Jinja block text so it's safe inside a single HTML attribute (og:*, twitter:*, meta description)."""
    return ' '.join(str(value).split())

# No SVG: it can carry script, and Blob would serve it as an active document.
IMAGE_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
# The first bytes each image type must start with, so a renamed HTML or script
# file is refused even when its extension looks right.
IMAGE_SIGNATURES = {
    'png': (b'\x89PNG\r\n\x1a\n',),
    'jpg': (b'\xff\xd8\xff',),
    'jpeg': (b'\xff\xd8\xff',),
    'gif': (b'GIF87a', b'GIF89a'),
}

LEADERSHIP_KEYWORDS = ('captain', 'lead', 'president', 'mentor', 'director')


@app.template_filter('member_roles')
def member_roles(member):
    """Every role a member holds: the main 'role' first, then the other 'roles', no repeats."""
    roles, seen = [], set()
    for role in [member.get('role') or '', *(member.get('roles') or [])]:
        role = str(role).strip()
        if role and role.lower() not in seen:
            seen.add(role.lower())
            roles.append(role)
    return roles


def _is_leadership(member):
    text = ' '.join(member_roles(member)).lower()
    return any(word in text for word in LEADERSHIP_KEYWORDS)


@app.template_filter('roster_order')
def roster_order(members):
    """Everyone on one roster, leadership first, otherwise in the order they were added.

    Sub-teams no longer split the roster into sections; each card carries its
    sub-team as a chip instead.
    """
    return sorted(members or [], key=lambda m: not _is_leadership(m))


# Members saved before this revamp carry a default photo path that was never a real
# file (the placeholder actually lives at assets/other/base.png), so those rows are
# treated as having no photo and fall through to the initials avatar.
PLACEHOLDER_PHOTOS = ('assets/profile/base.png', 'assets/other/base.png')


@app.template_filter('real_photo')
def real_photo(path):
    if not path:
        return ''
    return '' if any(p in path for p in PLACEHOLDER_PHOTOS) else path


@app.template_filter('initials')
def initials(name):
    parts = [p for p in str(name or '').split() if p]
    if not parts:
        return '?'
    return (parts[0][0] + (parts[-1][0] if len(parts) > 1 else '')).upper()


ROMAN_NUMERALS = ((10, 'X'), (9, 'IX'), (5, 'V'), (4, 'IV'), (1, 'I'))


@app.template_filter('roman')
def roman(number):
    """An award count as the Honor Plaque engraves it: I to XX, then plain digits."""
    number = int(number or 0)
    if not 0 < number <= 20:
        return str(number)
    out = ''
    for value, letters in ROMAN_NUMERALS:
        while number >= value:
            out += letters
            number -= value
    return out


def file_extension(filename):
    """Lowercase extension without the dot, or '' when there isn't one."""
    return filename.rsplit('.', 1)[1].lower() if '.' in filename else ''

def blob_path(*segments):
    """Build a Vercel Blob key from untrusted segments.

    Every segment is run through secure_filename so a crafted team number,
    member name or sponsor name cannot escape its folder (``../``) or inject
    extra path separators into the blob key.
    """
    safe = [secure_filename(str(seg)) or 'file' for seg in segments]
    return '/'.join(safe)

class UserFacingError(ValueError):
    """An error whose message is written for the admin and safe to show."""


def _content_matches(file, ext):
    """Whether the file's first bytes fit its extension. Types without a signature (STL) pass."""
    if ext not in IMAGE_SIGNATURES and ext != 'webp':
        return True
    head = file.stream.read(12)
    file.stream.seek(0)
    if ext == 'webp':
        return head[:4] == b'RIFF' and head[8:12] == b'WEBP'
    return head.startswith(IMAGE_SIGNATURES[ext])


def checked_upload(file, *segments, allowed, stem='file'):
    """Validate an uploaded file's extension, then store it under a safe key.

    Raises ValueError for a rejected extension so the caller's error handling
    surfaces it to the admin instead of writing an attacker-named blob.
    """
    ext = file_extension(file.filename or '')
    if ext not in allowed:
        raise UserFacingError(
            f'"{file.filename}" is not an accepted file type '
            f'({", ".join(sorted(allowed))}).')
    if not _content_matches(file, ext):
        raise UserFacingError(f'"{file.filename}" is not a real {ext.upper()} file.')
    stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    return upload_to_vercel_blob(file, blob_path(*segments, f'{stem}_{stamp}.{ext}'))

def get_time_ago(timestamp):
    """Convert timestamp to human-readable time ago string"""
    now = _utcnow()
    if timestamp.tzinfo is not None:
        timestamp = timestamp.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    diff = now - timestamp
    if diff.total_seconds() < 0:
        return "Just now"

    if diff.days > 365:
        years = diff.days // 365
        return f"{years} year{'s' if years > 1 else ''} ago"
    elif diff.days > 30:
        months = diff.days // 30
        return f"{months} month{'s' if months > 1 else ''} ago"
    elif diff.days > 0:
        return f"{diff.days} day{'s' if diff.days > 1 else ''} ago"
    elif diff.seconds > 3600:
        hours = diff.seconds // 3600
        return f"{hours} hour{'s' if hours > 1 else ''} ago"
    elif diff.seconds > 60:
        minutes = diff.seconds // 60
        return f"{minutes} minute{'s' if minutes > 1 else ''} ago"
    else:
        return "Just now"

def log_activity(activity_type, description, user=None, details=None):
    """Log an activity to the database"""
    try:
        activity = {
            'type': activity_type,
            'description': description,
            'user': user or (session.get('user') if 'user' in session else 'System'),
            'timestamp': _utcnow(),
            'details': details or {}
        }
        db['activities'].insert_one(activity)
    except Exception:
        logger.exception('Failed to log activity %s', activity_type)

AWARD_STYLE_KEYS = ('title', 'icon', 'layout', 'border', 'shimmer', 'sort')
AWARD_ORDER = [('sort', 1), ('_id', 1)]


def _award_copy(category, team_number):
    """A team's counter for one global award category, starting at 0."""
    doc = {k: category.get(k) for k in AWARD_STYLE_KEYS}
    doc.update(team_number=team_number, category_id=str(category['_id']), count=0)
    return doc


def link_team_award_categories():
    """Point team award rows at their global category (matched by title) so renames reach them.

    Rows made before categories were editable carry only a copy of the title.
    Cheap to repeat: it only touches rows that still lack a category_id.
    """
    unlinked = list(db['awards'].find({'team_number': {'$exists': True}, 'category_id': {'$exists': False}},
                                      {'title': 1}))
    if not unlinked:
        return
    by_title = {a.get('title'): str(a['_id']) for a in db['awards'].find({'team_number': {'$exists': False}},
                                                                          {'title': 1})}
    for row in unlinked:
        if row.get('title') in by_title:
            db['awards'].update_one({'_id': row['_id']}, {'$set': {'category_id': by_title[row['title']]}})


def seed_team_awards(team_number):
    """Give a team its own counter for every award category it is missing, starting at 0."""
    link_team_award_categories()
    have = {a.get('category_id') for a in db['awards'].find({'team_number': team_number}, {'category_id': 1})}
    new_docs = [_award_copy(a, team_number)
                for a in db['awards'].find({'team_number': {'$exists': False}})
                if str(a['_id']) not in have]
    if new_docs:
        db['awards'].insert_many(new_docs)

# type -> (icon, title, filter group). The group drives the Activity tab's filter chips.
ACTIVITY_TYPES = {
    'stats_update': ('📊', 'Statistics updated', 'site'),
    'competition_add': ('📅', 'Event scheduled', 'events'),
    'competition_update': ('✏️', 'Event updated', 'events'),
    'competition_delete': ('🗑️', 'Event deleted', 'events'),
    'team_add': ('🤖', 'Team added', 'teams'),
    'team_update': ('⚙️', 'Team updated', 'teams'),
    'team_delete': ('🗑️', 'Team deleted', 'teams'),
    'season_add': ('🗓️', 'New season started', 'teams'),
    'team_edit': ('✏️', 'Team page edited', 'teams'),
    'awards_update': ('🏆', 'Awards updated', 'awards'),
    'award_category_add': ('🏅', 'Award category added', 'awards'),
    'award_category_update': ('🏅', 'Award category changed', 'awards'),
    'award_category_delete': ('🗑️', 'Award category deleted', 'awards'),
    'user_add': ('👤', 'User created', 'people'),
    'user_update': ('👥', 'User updated', 'people'),
    'user_delete': ('🗑️', 'User deleted', 'people'),
    'password_reset': ('🔑', 'Password reset', 'people'),
    'password_change': ('🔑', 'Password changed', 'people'),
    'sign_out_everywhere': ('🚪', 'Signed out everywhere', 'people'),
    'two_step_on': ('🛡️', 'Two-step sign-in on', 'people'),
    'two_step_off': ('🛡️', 'Two-step sign-in off', 'people'),
    'two_step_codes': ('🛡️', 'Backup codes renewed', 'people'),
    'two_step_backup_used': ('🛡️', 'Backup code used', 'people'),
    'profile_update': ('🪪', 'Profile updated', 'people'),
    'device_sign_out': ('📱', 'Device signed out', 'people'),
    'reset_link_generate': ('🔗', 'Reset link generated', 'people'),
    'user_signup': ('🙋', 'Account requested', 'people'),
    'user_approve': ('✅', 'Account approved', 'people'),
    'user_reject': ('🚫', 'Account request rejected', 'people'),
    'roster_move': ('🔀', 'Roster changed', 'people'),
    'roster_link': ('🔗', 'Login linked to roster', 'people'),
    'sponsor_add': ('🤝', 'Sponsor added', 'sponsors'),
    'sponsor_update': ('💼', 'Sponsor updated', 'sponsors'),
    'sponsor_delete': ('🗑️', 'Sponsor deleted', 'sponsors'),
    'message_read': ('📬', 'Message read', 'messages'),
    'message_new': ('📩', 'Message marked unread', 'messages'),
    'message_archive': ('🗄️', 'Message archived', 'messages'),
    'message_delete': ('🗑️', 'Message deleted', 'messages'),
    'subscriber_remove': ('📭', 'Subscriber removed', 'messages'),
    'subscribers_export': ('📤', 'Subscriber list exported', 'messages'),
    'site_edit': ('🖊️', 'Site content edited', 'site'),
    'fundraiser_edit': ('💰', 'Fundraisers edited', 'events'),
    'signup_sheet': ('📝', 'Sign-up sheet changed', 'events'),
    'event_signup': ('🙋', 'Event sign-up changed', 'events'),
    'attendance': ('🕒', 'Sign-in sheet edited', 'people'),
    'discord_link': ('🔗', 'Discord link changed', 'people'),
}
ACTIVITY_GROUPS = (('people', 'People'), ('teams', 'Teams'), ('events', 'Events'), ('awards', 'Awards'),
                   ('sponsors', 'Sponsors'), ('messages', 'Messages'), ('site', 'Site'))


def get_activity_icon(activity_type):
    return ACTIVITY_TYPES.get(activity_type, ('📝',))[0]


def get_activity_title(activity_type):
    return ACTIVITY_TYPES.get(activity_type, (None, 'Activity'))[1]


def activity_types_in(group):
    return [t for t, (_, _, g) in ACTIVITY_TYPES.items() if g == group]

# --- MongoDB Connection (lazy) ---
_client = None
_db = None
_db_lock = threading.Lock()


def _ensure_core_indexes(database):
    """Indexes for the queries every page view makes.

    Each is created on its own so one failure (for example a unique index
    over data that already has duplicates) is logged without taking the site
    down or skipping the rest.
    """
    # A unique index on team_number alone predates seasons, and would reject
    # the second season's document for a team. Drop it if an earlier deploy
    # built it; this removes only the index, never data.
    try:
        existing = database['teams'].index_information().get('team_number_1')
        if existing and existing.get('unique'):
            database['teams'].drop_index('team_number_1')
            logger.warning('Dropped the pre-season unique index teams.team_number_1')
    except Exception:
        logger.exception('Could not inspect or drop teams.team_number_1')

    specs = [
        ('users', 'username', {'unique': True}),
        ('users', 'email', {}),
        # One profile per team per season.
        ('teams', [('team_number', 1), ('season', 1)], {'unique': True}),
        ('awards', 'team_number', {}),
        ('competitions', 'date', {}),
        ('activities', 'timestamp', {}),
        ('newsletter_subscribers', 'unsubscribe_token', {}),
        # One sign-in row per member per meeting day.
        ('attendance', [('user_id', 1), ('day', 1)], {'unique': True}),
        ('attendance', 'day', {}),
        ('signup_sheets', 'date', {}),
    ]
    for collection, key, options in specs:
        try:
            database[collection].create_index(key, **options)
        except Exception:
            logger.exception('Could not create index %s.%s', collection, key)


def get_db():
    global _client, _db
    if _db is None:
        with _db_lock:
            if _db is None:
                mongo_uri = os.getenv('MONGO_URI')
                if not mongo_uri:
                    raise RuntimeError("MONGO_URI environment variable is not set.")
                # serverSelectionTimeoutMS only bounds picking a server. Without
                # socket and connect timeouts a stalled read hangs until the
                # platform kills the function. A small pool keeps many warm
                # instances from exhausting the cluster's connection limit.
                client = MongoClient(mongo_uri, serverSelectionTimeoutMS=5000,
                                     connectTimeoutMS=5000, socketTimeoutMS=10000,
                                     maxPoolSize=10)
                database = client['mepham']
                _ensure_core_indexes(database)
                _client, _db = client, database
    return _db

class _DbProxy:
    def __getitem__(self, name):
        return get_db()[name]
    def __getattr__(self, name):
        return getattr(get_db(), name)

db = _DbProxy()

def _load_image_manifest():
    """Pixel sizes and WebP variants written by scripts/optimize_images.py."""
    path = os.path.join(app.static_folder, 'assets', 'image-manifest.json')
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        logger.exception('Could not read %s', path)
        return {}


image_manifest = _load_image_manifest()
app.jinja_env.globals['image_manifest'] = image_manifest

DEFAULT_IMAGE = 'assets/other/base.png'


def get_image_url(image_path, external=False):
    """URL for a stored image: a Vercel Blob URL as-is, or a local static file.

    A local path that does not exist falls back to the placeholder. Member
    rows used to default to `static/assets/profile/base.png`, which was never
    in the repo, so every member without an upload rendered a broken image.
    """
    if image_path and image_path.startswith(('http://', 'https://')):
        return image_path

    clean_path = (image_path or '').replace('\\', '/').removeprefix('/').removeprefix('static/')
    if not clean_path or not os.path.isfile(os.path.join(app.static_folder, clean_path)):
        clean_path = DEFAULT_IMAGE
    return url_for('static', filename=clean_path, _external=external)


# A global, not a context processor value, so imported macros (which get no
# template context) can use it too.
app.jinja_env.globals['get_image_url'] = get_image_url

class LazyList:
    """A list that runs its loader on first use and never raises.

    A failed load is logged and behaves as empty, so a database outage
    degrades the navigation instead of turning every page into a 500.
    """

    def __init__(self, loader):
        self._loader = loader
        self._items = None

    def _load(self):
        if self._items is None:
            try:
                self._items = self._loader()
            except Exception:
                logger.exception('LazyList: loader failed')
                self._items = []
        return self._items

    def __iter__(self):
        return iter(self._load())

    def __len__(self):
        return len(self._load())

    def __bool__(self):
        return bool(self._load())


def load_sponsors():
    """Every sponsor, highest tier first, then by name."""
    sponsors = []
    for sponsor in db['sponsors'].find():
        sponsor['_id'] = str(sponsor['_id'])
        sponsor['logo_path'] = sponsor.get('logo')
        sponsors.append(sponsor)
    return sorted(sponsors, key=sponsor_sort_key)


# A team document is a robot team unless `kind` says it is a group: a non-competing
# crew like Media or Fundraising, named by `title`, whose `team_number` is its URL slug.
GROUP_KIND = 'group'
ROBOT_TEAMS = {'kind': {'$ne': GROUP_KIND}}


def is_group(team):
    return (team or {}).get('kind') == GROUP_KIND


app.jinja_env.tests['group'] = is_group


def team_sort_key(team):
    """Robot teams by number, then groups by title."""
    name = (team.get('title') if is_group(team) else None) or team.get('team_number') or ''
    return is_group(team), name.lower()


def listed_teams():
    """One entry per team for the nav, sitemap and search, skipping teams hidden in their editor."""
    return sorted((t for t in _newest_season_docs().values() if not t.get('hidden')), key=team_sort_key)


@app.context_processor
def inject_global_data():
    # This runs for every render_template call, including error pages. The
    # nav query only happens if the template iterates nav_teams; awards and
    # sponsors are loaded by the views that show them.
    return dict(
        nav_teams=LazyList(listed_teams),
        site=site(),
        get_activity_icon=get_activity_icon,
        get_activity_title=get_activity_title,
    )


# --- Site content (api/site_content.py) ---------------------------------------------
# One stored document of overrides; templates read `site.<section>.<field>`.

SITE_CONTENT_ID = 'site_content'


def _site_overrides():
    doc = db['site_metadata'].find_one({'_id': SITE_CONTENT_ID}, {'values': 1}) or {}
    return doc.get('values') or {}


# Draft mode: an admin can collect changes in `draft` ({section: {field: value}}, the
# value the field will have once published; the default means "put back") and browse
# the real site with them applied before anyone else sees them.

def _site_draft():
    doc = db['site_metadata'].find_one({'_id': SITE_CONTENT_ID}, {'draft': 1}) or {}
    return doc.get('draft') or {}


def _with_draft(overrides, draft):
    """Published overrides with a draft laid on top, in the same shape."""
    out = {key: dict(fields) for key, fields in overrides.items() if isinstance(fields, dict)}
    for section_key, fields in draft.items():
        for field_key, value in (fields or {}).items():
            section, field = site_content.field_for(f'{section_key}.{field_key}')
            if not field:
                continue
            if value == field.default:
                out.get(section_key, {}).pop(field_key, None)
            else:
                out.setdefault(section_key, {})[field_key] = value
    return out


def site_draft_mode():
    """True while this admin is collecting changes in a draft (and previewing them)."""
    return bool(session.get('site_draft')) and session.get('role') == 'admin'


def _site_view_overrides():
    overrides = _site_overrides()
    return _with_draft(overrides, _site_draft()) if site_draft_mode() else overrides


def site():
    """This request's site content, read at most once and only if a template uses it."""
    if 'site_content' not in g:
        g.site_content = site_content.SiteContent(
            _site_view_overrides, on_error=lambda: logger.exception('Site content unavailable; using defaults'))
    return g.site_content


app.jinja_env.globals['site_draft_mode'] = site_draft_mode
# Settings that only matter while a "Show ..." switch is on (the site editor tucks them away).
app.jinja_env.globals['site_depends'] = site_content.DEPENDS


@app.after_request
def _private_while_previewing(response):
    # A page showing an unpublished draft must never be stored by a shared cache.
    if site_draft_mode() and response.mimetype == 'text/html':
        response.headers['Cache-Control'] = 'private, no-store'
    return response


_RICH_LINK = re.compile(r'<a href="([^"]*)"[^>]*>(.*?)</a>', re.S)


def _rich_without_closed_links(text, paragraphs=True):
    # Written content may link to a page that is under construction; keep the words, drop the link.
    html = site_content.rich(text, paragraphs=paragraphs)
    return Markup(_RICH_LINK.sub(
        lambda m: m.group(2) if link_closed(Markup(m.group(1)).unescape()) else m.group(0), str(html)))


app.jinja_env.filters['rich'] = _rich_without_closed_links
app.jinja_env.filters['rich_inline'] = lambda text: _rich_without_closed_links(text, paragraphs=False)
app.jinja_env.filters['nl_lines'] = lambda text: [line.strip() for line in (text or '').splitlines() if line.strip()]
app.jinja_env.filters['css_url'] = site_content.css_url
app.jinja_env.filters['short_hash'] = lambda text: hashlib.sha1(str(text).encode('utf-8')).hexdigest()[:12]

# Site search (static/js/script.js). Team pages come from the nav list the page already loaded.
SEARCH_PAGES = [
    ('Home', 'index', 'Welcome to Mepham Robotics — VEX V5 team homepage, timeline, and stats',
     'home robotics vex v5 team homepage mepham', False),
    ('About Us', 'about', 'Our mission, values, history, and team culture',
     'about mission values history team culture sub-teams diversity', False),
    ('Achievements', 'achievements', 'Awards, competition results, and season highlights',
     'awards achievements competitions results trophies seasons', False),
    ('Events', 'events_page', 'Calendar of competitions, outreach, fundraisers and meetings',
     'events calendar schedule competitions tournaments outreach meetings dates subscribe ics', False),
    ('Alumni', 'alumni', 'Where past members went: colleges, majors and careers',
     'alumni graduates former members college university majors careers class of where are they now', False),
    ('Donate', 'donate', 'Support our team through sponsorship and donations',
     'donate sponsor support fundraising givebutter tiers', False),
    ('Contact', 'contact', 'Get in touch — contact form, meeting schedule, and FAQ',
     'contact email form meeting schedule faq questions', False),
    ('Glossary', 'glossary', 'Robotics terms and definitions from A to Z',
     'glossary terms definitions dictionary pid autonomous drivetrain', True),
    ('Branding Guide', 'branding', 'Official team colors, fonts, and logo usage',
     'branding colors fonts logo maroon gold style guide', True),
    ('Design Standards', 'standards', 'Build standards, code style, and naming conventions',
     'standards design build code style naming conventions', True),
    ('Member Hub', 'resources', 'Team links, this week at a glance, and the drivetrain calculator',
     'resources hub guides links tools members downloads calculator gear ratio drivetrain speed', True),
    ('New Member Guide', 'guide_page', 'A step-by-step tour of every part of the site',
     'guide tutorial help start here new member how to tour onboarding walkthrough', True),
    ('Safety Quiz', 'safety_quiz', 'Interactive safety quiz — test your workshop knowledge',
     'safety quiz test workshop lab rules ppe', False),
    ('Engineering Notebook', 'notebook', 'Public engineering notebook — design process and logs',
     'notebook engineering design process testing iteration', True),
    ('My Account', 'account', 'Change your password, sign out other devices, and set up two-step sign-in',
     'account password settings security two-step 2fa authenticator sign out devices', True),
    ('Privacy Policy', 'privacy', 'How we handle your data and privacy', 'privacy policy data cookies', False),
    ('Site Credits', 'credits_page', 'Website credits and acknowledgments',
     'credits site acknowledgments technologies', False),
]


def search_index(teams):
    """Pages the search box offers; member-only pages only to signed-in visitors."""
    signed_in = 'user' in session
    pages = [{'title': title, 'url': url_for(endpoint), 'desc': desc, 'keywords': keywords, 'members': members}
             for title, endpoint, desc, keywords, members in SEARCH_PAGES if signed_in or not members]
    pages[7:7] = [_search_entry(t) for t in teams]
    return pages


def _search_entry(t):
    url = url_for('team_page', team_number=t['team_number'])
    if is_group(t):
        title = t.get('title') or t['team_number']
        return {'title': title, 'url': url, 'desc': f'The {title} group: members, goals and journey',
                'keywords': f"{title} {t['team_number']} group crew", 'members': False}
    return {'title': f"{t['team_number']} Team", 'url': url,
            'desc': f"Team {t['team_number']}" + (f" · {t['nickname']}" if t.get('nickname') else '')
            + ' robot details and competition info',
            'keywords': f"{t['team_number']} {t.get('nickname') or ''} robot team", 'members': False}


app.jinja_env.globals['search_index'] = search_index
app.jinja_env.globals.update(
    fmt_time=site_content.fmt_time, fmt_days=site_content.fmt_days, fmt_schedule=site_content.fmt_schedule,
    social_links=site_content.social_links, announcement_live=site_content.announcement_live,
    club_now=lambda: club_now(), club_timezone=CLUB_TIMEZONE)

USER_ROLES = ('member', 'editor', 'admin')
# Each role can do everything the roles before it can.
ROLE_RANK = {role: rank for rank, role in enumerate(USER_ROLES)}


def role_at_least(role, needed):
    return ROLE_RANK.get(role, 0) >= ROLE_RANK[needed]


def _wants_json():
    return '/api/' in request.path

def _safe_next(target):
    """Only allow same-site relative paths as post-login redirects."""
    if (target and target.startswith('/') and not target.startswith(('//', '/\\'))
            and not any(ord(c) < 0x21 or c == '\\' for c in target)):
        parsed = urllib.parse.urlsplit(target)
        if not parsed.scheme and not parsed.netloc:
            return target
    return url_for('index')

def _same_site_referrer():
    """The page this request came from, as a path, when it was one of ours; otherwise ''.

    A redirect to the raw Referer header would send the browser wherever another site's
    page said it came from.
    """
    referrer = urllib.parse.urlsplit(request.referrer or '')
    if referrer.netloc != request.host or not referrer.path.startswith('/'):
        return ''
    target = referrer.path + (f'?{referrer.query}' if referrer.query else '')
    return target if _safe_next(target) == target else ''


def _login_redirect():
    return redirect(url_for('login', next=request.full_path.rstrip('?')))

def _current_db_user():
    """Look up the DB user backing the current session.

    Returns the user doc (role, session_version) or None if there is no
    session, the user no longer exists, or the session predates a password
    reset / role change / deletion (session_version mismatch). Missing
    session_version on either side is treated as 0, so existing users and
    sessions keep working without a migration.
    """
    if 'user' not in session:
        return None
    user = db['users'].find_one({'username': session['user']},
                                {'role': 1, 'session_version': 1, 'status': 1, 'signed_out': 1})
    if not user or user.get('session_version', 0) != session.get('session_version', 0):
        return None
    # A signed-out session stays dead even if someone kept a copy of its cookie.
    if session.get('sid') and session['sid'] in (user.get('signed_out') or []):
        return None
    # Accounts made before sign-up existed have no status and count as active.
    if user.get('status', 'active') != 'active':
        return None
    _touch_session(user)
    return user


# How often a signed-in device's "last active" time is written back.
SESSION_SEEN_EVERY = datetime.timedelta(minutes=10)


def _touch_session(user):
    """Note that this device is still in use, at most once per SESSION_SEEN_EVERY."""
    sid, now = session.get('sid'), _utcnow()
    if not sid or now.timestamp() - session.get('seen', 0) < SESSION_SEEN_EVERY.total_seconds():
        return
    session['seen'] = now.timestamp()
    db['users'].update_one({'_id': user['_id'], 'sessions.sid': sid}, {'$set': {'sessions.$.seen': now}})

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if _current_db_user() is None:
            session.clear()
            if _wants_json():
                return jsonify({'error': 'Please sign in again.'}), 401
            return _login_redirect()
        return f(*args, **kwargs)
    return decorated

def role_required(role):
    def decorator(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            user = _current_db_user()
            if user is None:
                session.clear()
                if _wants_json():
                    return jsonify({'error': 'Please sign in again.'}), 401
                return _login_redirect()
            db_role = user.get('role', 'member')
            if session.get('role') != db_role:
                session['role'] = db_role
            if not role_at_least(db_role, role):
                if _wants_json():
                    return jsonify({'error': 'You do not have permission to do that.'}), 403
                flash('You do not have permission to access that page.', 'error')
                return redirect(url_for('index'))
            return f(*args, **kwargs)
        return decorated
    return decorator

# --- Auth helpers: rate limiting, reset tokens, email ---
LOGIN_MAX_ATTEMPTS = 5
# A botnet can rotate IPs, so an account also locks after this many failures
# across *all* addresses inside the same window.
LOGIN_MAX_ACCOUNT_ATTEMPTS = 20
# One address trying a common password on many accounts never trips a per-account limit,
# so failures are also capped per address across every account. Kept generous: a whole
# school can share one address.
LOGIN_MAX_IP_ATTEMPTS = 40
LOGIN_WINDOW = datetime.timedelta(minutes=15)
PASSWORD_MIN_LENGTH = 8
# bcrypt reads only the first 72 bytes, so anything longer would be silently cut short.
PASSWORD_MAX_BYTES = 72
RESET_TOKEN_TTL = datetime.timedelta(hours=1)
_auth_indexes_ready = False

def _password_length_error(password, subject='Password'):
    """Why this new password's length is not acceptable, or '' when it is."""
    if len(password) < PASSWORD_MIN_LENGTH:
        return f'{subject} must be at least {PASSWORD_MIN_LENGTH} characters.'
    if len(password.encode('utf-8')) > PASSWORD_MAX_BYTES:
        return f'{subject} must be {PASSWORD_MAX_BYTES} characters or fewer.'
    return ''


def _utcnow():
    """Naive UTC now; MongoDB TTL indexes compare against UTC."""
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

def _client_ip():
    # Trusted: Vercel overwrites X-Forwarded-For with the real client IP (spoofable if hosted elsewhere).
    forwarded = request.headers.get('X-Forwarded-For', '')
    return forwarded.split(',')[0].strip() or request.remote_addr or ''

def _ensure_auth_indexes():
    global _auth_indexes_ready
    if _auth_indexes_ready:
        return
    db['login_attempts'].create_index('created_at', expireAfterSeconds=int(LOGIN_WINDOW.total_seconds()))
    db['login_attempts'].create_index([('key', 1), ('ip', 1), ('created_at', 1)])
    db['login_attempts'].create_index([('ip', 1), ('created_at', 1)])
    db['password_resets'].create_index('created_at', expireAfterSeconds=int(RESET_TOKEN_TTL.total_seconds()))
    db['password_resets'].create_index('token_hash', unique=True)
    _auth_indexes_ready = True

def _window_lockout(query, limit):
    """Minutes until the oldest attempt in the window ages out, or 0."""
    since = _utcnow() - LOGIN_WINDOW
    attempts = list(db['login_attempts'].find(
        dict(query, created_at={'$gte': since})).sort('created_at', 1).limit(limit))
    if len(attempts) < limit:
        return 0
    unlock_at = attempts[0]['created_at'] + LOGIN_WINDOW
    return max(1, math.ceil((unlock_at - _utcnow()).total_seconds() / 60))


def _lockout_minutes(key, ip):
    """Minutes until this account may try again from this IP, or 0.

    Three limits apply: a tight one for this (account, IP) pair, a looser
    account-wide one so rotating source addresses does not reset the counter,
    and one per address across all accounts so rotating usernames does not either.
    """
    return max(
        _window_lockout({'key': key, 'ip': ip}, LOGIN_MAX_ATTEMPTS),
        _window_lockout({'key': key}, LOGIN_MAX_ACCOUNT_ATTEMPTS),
        _window_lockout({'ip': ip}, LOGIN_MAX_IP_ATTEMPTS) if ip else 0,
    )

def _record_attempt(key, ip):
    _ensure_auth_indexes()
    db['login_attempts'].insert_one({'key': key, 'ip': ip, 'created_at': _utcnow()})

def _clear_attempts(key, ip=None):
    query = {'key': key}
    if ip is not None:
        query['ip'] = ip
    db['login_attempts'].delete_many(query)

# --- Generic per-IP rate limiting for public JSON endpoints ---
RATE_LIMIT_TTL = datetime.timedelta(hours=1)
_rate_limit_index_ready = False


def _ensure_rate_limit_index():
    global _rate_limit_index_ready
    if _rate_limit_index_ready:
        return
    db['rate_limits'].create_index('created_at',
                                   expireAfterSeconds=int(RATE_LIMIT_TTL.total_seconds()))
    db['rate_limits'].create_index([('bucket', 1), ('ip', 1), ('created_at', 1)])
    _rate_limit_index_ready = True


def rate_limit(bucket, ip, limit, window):
    """Record a hit and report whether this IP is over the limit.

    Returns the number of seconds until the caller may retry, or 0 when the
    request is allowed. The hit is recorded either way, so hammering a locked
    bucket keeps it locked.
    """
    _ensure_rate_limit_index()
    now = _utcnow()
    db['rate_limits'].insert_one({'bucket': bucket, 'ip': ip, 'created_at': now})
    hits = list(db['rate_limits'].find(
        {'bucket': bucket, 'ip': ip, 'created_at': {'$gte': now - window}}
    ).sort('created_at', 1).limit(limit + 1))
    if len(hits) <= limit:
        return 0
    return max(1, int((hits[0]['created_at'] + window - now).total_seconds()))


# --- Contact form helpers ---
CONTACT_MAX_ATTEMPTS = 3
CONTACT_WINDOW = datetime.timedelta(minutes=15)
CONTACT_NAME_MAX = 100
CONTACT_EMAIL_MAX = 254
CONTACT_MESSAGE_MAX = 4000
# Topics the contact form offers. Anything else is stored as 'general'.
CONTACT_TOPICS = ('join', 'sponsor', 'general', 'alumni')
_contact_indexes_ready = False

def _ensure_contact_indexes():
    global _contact_indexes_ready
    if _contact_indexes_ready:
        return
    db['contact_attempts'].create_index('created_at', expireAfterSeconds=int(CONTACT_WINDOW.total_seconds()))
    db['contact_attempts'].create_index([('key', 1), ('ip', 1)])
    db['contact_messages'].create_index([('created_at', -1)])
    _contact_indexes_ready = True

def _contact_lockout_minutes(ip):
    """Minutes until this IP may send another message, or 0 if not limited."""
    since = _utcnow() - CONTACT_WINDOW
    attempts = list(db['contact_attempts'].find(
        {'key': 'contact', 'ip': ip, 'created_at': {'$gte': since}}).sort('created_at', 1))
    if len(attempts) < CONTACT_MAX_ATTEMPTS:
        return 0
    unlock_at = attempts[0]['created_at'] + CONTACT_WINDOW
    return max(1, math.ceil((unlock_at - _utcnow()).total_seconds() / 60))

def _record_contact_attempt(ip):
    _ensure_contact_indexes()
    db['contact_attempts'].insert_one({'key': 'contact', 'ip': ip, 'created_at': _utcnow()})

def _looks_like_email(email):
    local, _, domain = email.partition('@')
    return bool(local) and '.' in domain and not domain.startswith('.') and not domain.endswith('.')


def _validate_contact(payload):
    """Return (cleaned, error). cleaned is None when error is set."""
    def _text(value):
        return value.strip() if isinstance(value, str) else ''

    name = _text(payload.get('name'))
    email = _text(payload.get('email')).lower()
    message = _text(payload.get('message'))
    topic = _text(payload.get('topic')).lower()
    if topic not in CONTACT_TOPICS:
        topic = 'general'

    if not name:
        return None, 'Please enter your name.'
    if len(name) > CONTACT_NAME_MAX:
        return None, f'Name must be {CONTACT_NAME_MAX} characters or fewer.'
    if not email:
        return None, 'Please enter your email address.'
    if len(email) > CONTACT_EMAIL_MAX:
        return None, f'Email must be {CONTACT_EMAIL_MAX} characters or fewer.'
    if not _looks_like_email(email):
        return None, 'Please enter a valid email address.'
    if not message:
        return None, 'Please enter a message.'
    if len(message) > CONTACT_MESSAGE_MAX:
        return None, f'Message must be {CONTACT_MESSAGE_MAX} characters or fewer.'

    return {'name': name, 'email': email, 'message': message, 'topic': topic}, None

def _hash_token(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()

def _public_url(endpoint, **values):
    """An absolute link for use outside the site (emails, exports), honouring PUBLIC_BASE_URL."""
    public_base = os.getenv('PUBLIC_BASE_URL', '')
    if public_base:
        return public_base.rstrip('/') + url_for(endpoint, **values)
    return url_for(endpoint, _external=True, **values)


def _build_reset_link(token):
    """Build the absolute reset-password link for a freshly issued token."""
    return _public_url('reset_password', token=token)


def _issue_reset_link(user):
    """Replace any earlier reset token for this user and return the new link."""
    _ensure_auth_indexes()
    token = secrets.token_urlsafe(32)
    db['password_resets'].delete_many({'user_id': user['_id']})
    db['password_resets'].insert_one({'user_id': user['_id'], 'token_hash': _hash_token(token),
                                      'created_at': _utcnow()})
    return _build_reset_link(token)


def _find_reset(token):
    _ensure_auth_indexes()
    doc = db['password_resets'].find_one({'token_hash': _hash_token(token)})
    if not doc or _utcnow() - doc['created_at'] > RESET_TOKEN_TTL:
        return None
    return doc

def _no_referrer(rv):
    """Wrap a view return value and set Referrer-Policy: no-referrer (keeps reset tokens out of Referer)."""
    resp = app.make_response(rv)
    resp.headers['Referrer-Policy'] = 'no-referrer'
    return resp

# --- CSRF protection -------------------------------------------------------
# Every state-changing request must echo a per-session token. The check is a
# before_request hook rather than a per-view decorator so new routes are
# protected by default instead of by remembering to opt in.
CSRF_FIELD = '_csrf_token'
CSRF_HEADER = 'X-CSRF-Token'
SAFE_METHODS = {'GET', 'HEAD', 'OPTIONS', 'TRACE'}
# The secret token in the URL already proves the request is genuine, and mail
# clients' one-click unsubscribe (RFC 8058) posts without a session.
CSRF_EXEMPT_ENDPOINTS = {'unsubscribe'}


def csrf_token():
    token = session.get(CSRF_FIELD)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_FIELD] = token
    return token


app.jinja_env.globals['csrf_token'] = csrf_token


def _submitted_csrf_token():
    if request.form.get(CSRF_FIELD):
        return request.form[CSRF_FIELD]
    if request.headers.get(CSRF_HEADER):
        return request.headers[CSRF_HEADER]
    if request.is_json:
        return (request.get_json(silent=True) or {}).get(CSRF_FIELD, '')
    return ''


@app.before_request
def verify_csrf():
    if request.method in SAFE_METHODS or app.config.get('WTF_CSRF_DISABLED'):
        return None
    if request.endpoint in CSRF_EXEMPT_ENDPOINTS:
        return None
    expected = session.get(CSRF_FIELD, '')
    submitted = _submitted_csrf_token()
    if not expected or not submitted or not hmac.compare_digest(str(submitted), expected):
        if _wants_json():
            return jsonify({'error': 'Your session expired. Refresh the page and try again.'}), 400
        abort(400)
    return None


# --- Under construction ----------------------------------------------------------
# Site settings -> Under construction swaps public pages for a notice. Editors and
# admins still see the real page (with a strip saying visitors do not), so the
# rebuild can be checked before it is switched back on.

def construction_bypassed():
    user = _current_db_user()
    return bool(user) and role_at_least(user.get('role', 'member'), 'editor')


def page_under_construction():
    # Checked by endpoint first so static files and the API never load site content.
    return (request.endpoint in site_content.CONSTRUCTION_PAGES
            and site_content.under_construction(site().construction, request.endpoint))


app.jinja_env.globals['page_under_construction'] = page_under_construction


def link_closed(url):
    """True when `url` is one of our pages that visitors would find under construction.

    Templates hide such links (nav, footer, buttons) so nobody is sent to a 503
    notice. Editors and admins see the real page, so they keep the links."""
    if not has_request_context():
        return False
    parts = urllib.parse.urlsplit(url or '')
    if parts.scheme or parts.netloc or not parts.path.startswith('/'):
        return False
    try:
        endpoint, _ = app.url_map.bind('localhost').match(parts.path, method='GET')
    except HTTPException:
        return False
    if endpoint not in site_content.CONSTRUCTION_PAGES:
        return False
    if 'construction_bypassed' not in g:
        g.construction_bypassed = construction_bypassed()
    return not g.construction_bypassed and site_content.under_construction(site().construction, endpoint)


app.jinja_env.globals['link_closed'] = link_closed


@app.before_request
def under_construction():
    if request.method not in SAFE_METHODS or not page_under_construction() or construction_bypassed():
        return None
    response = app.make_response((render_template('construction.html'), 503))
    response.headers['Retry-After'] = '86400'
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.errorhandler(400)
def bad_request(e):
    if _wants_json():
        return jsonify({'error': 'That request could not be understood.'}), 400
    return render_template('400.html'), 400


@app.errorhandler(413)
def payload_too_large(e):
    megabytes = MAX_UPLOAD_BYTES // (1024 * 1024)
    if _wants_json():
        return jsonify({'error': f'File too large (max {megabytes} MB).'}), 413
    flash(f'That file is too large. The limit is {megabytes} MB.', 'error')
    return redirect(_same_site_referrer() or url_for('index')), 302


# --- Security headers ------------------------------------------------------
# One policy for every page: no inline script anywhere, including the admin
# dashboard, whose controls are wired through delegated listeners.
_BASE_CSP = [
    "default-src 'self'",
    "base-uri 'self'",
    "object-src 'none'",
    "frame-ancestors 'none'",
    "form-action 'self'",
    "img-src 'self' data: blob: https:",
    "font-src 'self' https://fonts.gstatic.com data:",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    # The team page's 3D viewer fetches the uploaded .stl from Vercel Blob.
    "connect-src 'self' https://*.public.blob.vercel-storage.com",
    # The donation page embeds a Givebutter widget; the contact page loads a
    # Google Maps embed on request.
    # The settings editor previews the site's own pages in a frame.
    "frame-src 'self' https://givebutter.com https://www.google.com",
]


def _csp_for(path):
    # Scripts come from this site only. The chat's markdown libraries and the team page's
    # 3D viewer used to load from public CDNs, which host every npm package: allowing a
    # whole CDN meant any injected markup could pull in a script of the attacker's choosing.
    policy = _BASE_CSP + ["script-src 'self'"]
    if _framed_preview():
        policy = [part.replace("frame-ancestors 'none'", "frame-ancestors 'self'") for part in policy]
    return '; '.join(policy)


def _framed_preview():
    """The settings editor's preview: an admin asking for a page with ?preview=1. Only that
    may be framed, and only by this site; everything else refuses every frame."""
    return request.args.get('preview') == '1' and session.get('role') == 'admin'


@app.after_request
def add_security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN' if _framed_preview() else 'DENY')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault(
        'Permissions-Policy', 'geolocation=(), microphone=(), camera=(), interest-cohort=()')
    response.headers.setdefault('Content-Security-Policy', _csp_for(request.path))
    if os.getenv('VERCEL'):
        response.headers.setdefault(
            'Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
    return response


# --- Static asset versioning ----------------------------------------------
# Static files are served with `immutable` and a one-year max-age, so a URL
# without a version can pin a stale stylesheet in a browser for a year. This
# stamps every url_for('static', ...) with a hash of the file's contents, which
# makes the aggressive caching safe and removes the hand-maintained ?v=N.
#
# Not the modification time: Vercel packs every file into the function bundle
# with the same fixed 2018 timestamp, so an mtime-based version was identical
# for every file on every deploy and returning visitors kept year-old CSS and JS.
_static_versions = {}


def _static_version(filename):
    if filename not in _static_versions:
        digest = hashlib.sha1()
        try:
            with open(os.path.join(app.static_folder, filename), 'rb') as handle:
                for chunk in iter(lambda: handle.read(65536), b''):
                    digest.update(chunk)
            _static_versions[filename] = digest.hexdigest()[:10]
        except OSError:
            _static_versions[filename] = '0'
    return _static_versions[filename]


@app.url_defaults
def add_static_version(endpoint, values):
    if endpoint == 'static' and values.get('filename'):
        values.setdefault('v', _static_version(values['filename']))


@app.route('/healthz')
def healthz():
    """Liveness probe that also confirms the database answers."""
    try:
        get_db().command('ping')
        return jsonify({'status': 'ok', 'database': 'up'})
    except Exception:
        logger.exception('healthz: database ping failed')
        return jsonify({'status': 'degraded', 'database': 'down'}), 503


COURSE_UPCOMING = 4


def club_now():
    """Naive wall-clock time where the club is.

    Admins enter event times as local wall-clock time in a datetime-local
    input, and they are stored without a zone. Comparing them against the
    server clock (UTC on Vercel) made events leave the homepage four or five
    hours before they started.
    """
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo(CLUB_TIMEZONE)).replace(tzinfo=None)
    except Exception:
        return datetime.datetime.now()


@app.route('/')
def index():
    stats = public_stats(db['site_metadata'].find_one({'_id': 'global_stats'}))
    now = club_now()
    competition = next_competition(now)
    settings = site().fundraisers
    fundraisers = (site_content.fundraiser_cards(settings.entries, club_now(), settings.max_shown)
                   if settings.mode != 'never' else [])
    home = site().home
    return render_template('index.html', active_page='index', stats=stats,
                           course=season_course(competition, now), fundraisers=fundraisers,
                           teams=season_teams() if home.show_teams else [],
                           latest=home_latest() if home.show_latest else [],
                           live_event=live_competition() if home.show_live and robotevents.get_token() else None,
                           sponsors=load_sponsors() if home.show_sponsors else [])


def last_competition(now):
    """The last competition or scrimmage that is over: one still going on is in the live ticker instead."""
    return next((i for i in map(events.event_item, db['competitions'].find(
        {'date': {'$lt': now}, **events.competitive_query()}).sort('date', -1).limit(5)) if i and i['end'] < now), None)


def season_course(competition, now):
    """The homepage season line: the last competition, then the next few events.

    {'stops': [event items], 'selected': index, 'progress': how far along the line today is}.
    The next competition is always a stop, and the one selected, however many outreach
    events come before it. Upcoming stops carry `countdown` and `seconds` to go.
    """
    rows = list(db['competitions'].find({'date': {'$gte': now}}).sort('date', 1).limit(COURSE_UPCOMING))
    if competition and all(row['_id'] != competition['_id'] for row in rows):
        rows[COURSE_UPCOMING - 1:] = [competition]
    upcoming = [item for item in map(events.event_item, rows) if item]
    for item in upcoming:
        item.update(countdown=countdown_parts(item['start'], now),
                    seconds=int((item['start'] - now).total_seconds()),
                    is_next=bool(competition) and item['id'] == str(competition['_id']))
    last = last_competition(now)
    stops = ([last] if last else []) + upcoming
    progress = 0
    if last and upcoming:
        progress = (now - last['start']) / (upcoming[0]['start'] - last['start'])
    elif last:
        progress = 1
    return {'stops': stops, 'progress': round(progress, 3),
            'selected': next((n for n, s in enumerate(stops) if s.get('is_next')), len(stops) - len(upcoming)
                             if upcoming else 0)}


def season_teams():
    """The robot teams of the newest season, for the homepage row."""
    teams = [t for t in listed_teams() if not is_group(t)]
    newest = max((t.get('season') or '' for t in teams), default='')
    return [t for t in teams if (t.get('season') or '') == newest]


def countdown_parts(when, now):
    """Days, hours, minutes and seconds until `when`, two digits each, so the homepage countdown
    shows the real numbers before (or without) home.js taking over the ticking."""
    left = max(0, int((when - now).total_seconds()))
    days, left = divmod(left, 86400)
    hours, left = divmod(left, 3600)
    minutes, seconds = divmod(left, 60)
    return {'days': f'{days:02d}', 'hours': f'{hours:02d}', 'minutes': f'{minutes:02d}', 'seconds': f'{seconds:02d}'}


def next_competition(now):
    """The next competition or scrimmage, not the next library visit: the homepage countdown and
    the Member Hub both count down to it."""
    return db['competitions'].find_one({'date': {'$gte': now}, **events.competitive_query()}, sort=[('date', 1)])


def live_competition():
    """The competition or scrimmage on the calendar that is happening right now, as an event item."""
    now = club_now()
    earliest = now - datetime.timedelta(hours=max(events.DURATION_HOURS.values()))
    for row in db['competitions'].find({'date': {'$gte': earliest, '$lte': now}, **events.competitive_query()}):
        item = events.event_item(row)
        if item and item['start'] <= now <= item['end']:
            return item
    return None


def home_latest():
    """Cards for "Latest from the club", each built from another part of the site.

    The last competition, awards won, the newest alumni class and the last
    fundraiser, as [{icon, kicker, title, text, url, link}] in that order,
    skipping any with nothing to show. Fewer than two cards: an empty list,
    so a new site does not show one lonely card.
    """
    cards = []
    now = club_now()
    item = last_competition(now)
    if item:
        cards.append({'icon': 'flag', 'kicker': 'Last competition', 'title': item['name'],
                      'text': f"{item['start']:%B} {item['start'].day}, {item['start'].year}"
                              + (f" · {item['location']}" if item['location'] else ''),
                      'url': url_for('event_page', event_id=item['id']), 'link': 'Event page'})
    # Club-wide award rows only (team rows repeat them), in one small query.
    won = [a for a in db['awards'].find({'team_number': {'$exists': False}}, {'title': 1, 'count': 1})
           if int(a.get('count') or 0) > 0]
    if won:
        total = sum(int(a['count']) for a in won)
        best = max(won, key=lambda a: int(a['count']))
        cards.append({'icon': 'trophy', 'kicker': 'Awards won', 'title': f"{total} award{'s' if total != 1 else ''}",
                      'text': f"Most won: {best.get('title') or 'Award'} ×{int(best['count'])}",
                      'url': url_for('achievements'), 'link': 'Achievements'})
    alumni = site_content.alumni_view(site().alumni.people)
    if alumni['classes']:
        year, people = alumni['classes'][0]
        schools = sorted({p['school'] for p in people if p.get('school')})
        cards.append({'icon': 'graduation-cap', 'kicker': 'Newest alumni', 'title': f'Class of {year}',
                      'text': f"{len(people)} graduate{'s' if len(people) != 1 else ''}"
                              + (f" · {', '.join(schools[:2])}{' and more' if len(schools) > 2 else ''}" if schools else ''),
                      'url': url_for('alumni'), 'link': 'Alumni'})
    fundraisers = site().fundraisers
    past, _ = site_content.past_fundraisers(fundraisers.entries, fundraisers.history, now)
    done = next((f for f in past if f.get('raised')), None)
    if done:
        cards.append({'icon': 'piggy-bank', 'kicker': 'Last fundraiser', 'title': f"${done['raised']:,} raised",
                      'text': f"{done['name']} · {done['day']:%B %Y}", 'url': url_for('donate'), 'link': 'Donate'})
    return cards if len(cards) > 1 else []

def subteam_people():
    """Current members by sub-team, keyed by the sub-team's name in lower case, leads first.

    Taken from the newest season of every listed team, so a sub-team card on the
    About page can show who is on it. People without a sub-team are left out.
    """
    people = {}
    for team in listed_teams():
        for m in team.get('members') or []:
            key = (m.get('subteam') or '').strip().lower()
            if key and (m.get('name') or '').strip():
                people.setdefault(key, []).append({
                    'full_name': m['name'].strip(), 'photo': m.get('photo') or '', 'lead': _is_leadership(m),
                    'roles': member_roles(m), 'team_number': team['team_number'],
                    'team_label': (team.get('title') or team['team_number']) if is_group(team) else team['team_number']})
    for members in people.values():
        members.sort(key=lambda p: (not p['lead'], p['full_name'].lower()))
    return people


@app.route('/about')
def about():
    try:
        people = subteam_people()
    except Exception:
        # The About page is mostly copy; without rosters the cards just show no members.
        logger.exception('Could not load sub-team members for /about')
        people = {}
    return render_template('about.html', active_page='about', subteam_people=people)

def achievements_view():
    """Everything the achievements page shows, built from award rows, teams and past events.

    Club-wide category rows carry the headline counts; each team's own counters add the
    per-team breakdown. Team rows made before categories were linked match by title.
    """
    rows = list(db['awards'].find().sort(AWARD_ORDER))
    categories = [a for a in rows if 'team_number' not in a]
    by_title = {a.get('title'): str(a['_id']) for a in categories}
    teams = [t for t in listed_teams() if not is_group(t)]
    team_rows = {t['team_number']: [] for t in teams}
    winners = {}
    for row in rows:
        count = int(row.get('count') or 0)
        if row.get('team_number') in team_rows and count > 0:
            team_rows[row['team_number']].append(dict(row, count=count, icon=row.get('icon') or AWARD_ICONS[0]))
            key = row.get('category_id') or by_title.get(row.get('title'))
            winners.setdefault(key, []).append({'team_number': row['team_number'], 'count': count})

    total = sum(int(a.get('count') or 0) for a in categories)
    earned, unearned = [], []
    for a in categories:
        a['count'] = int(a.get('count') or 0)
        a['icon'] = a.get('icon') or AWARD_ICONS[0]
        a['featured'] = a.get('border') == 'gold' or bool(a.get('shimmer'))
        a['share'] = round(100 * a['count'] / total) if total else 0
        a['teams'] = sorted(winners.get(str(a['_id']), []), key=lambda w: -w['count'])
        (earned if a['count'] else unearned).append(a)

    team_cards = [{'number': t['team_number'], 'nickname': t.get('nickname') or '',
                   'total': sum(r['count'] for r in team_rows[t['team_number']]),
                   'awards': team_rows[t['team_number']]} for t in teams]
    team_cards.sort(key=lambda c: -c['total'])

    limit = site().achievements.history_limit or 12
    log = list(db['competitions'].find({'date': {'$lt': club_now()}, **events.competitive_query()})
               .sort('date', -1).limit(limit + 1))
    more_events = len(log) > limit
    log = log[:limit]
    for event in log:
        event['season'] = current_season(event['date']).replace('-', '–')
    return {
        'earned': earned, 'unearned': unearned, 'has_awards': bool(categories),
        'featured': [a for a in earned if a['featured']],
        'total': total, 'team_cards': team_cards, 'past_events': log, 'more_events': more_events,
        'top_count': max((a['count'] for a in earned), default=0),
        'top_team_total': max((c['total'] for c in team_cards), default=0),
        'seasons': list(dict.fromkeys(e['season'] for e in log)),
    }


@app.route('/achievements')
def achievements():
    return render_template('achievements.html', active_page='achievements', **achievements_view(),
                           live_results=bool(robotevents.get_token()) and site().achievements.show_live)

# --- Events page and calendar feeds ---------------------------------------------------
UPCOMING_LIST_LIMIT = 40
RECENT_EVENTS_SHOWN = 4
# How far back the subscription feed reaches, so last month's events stay in calendars.
FEED_HISTORY = datetime.timedelta(days=90)


def _club_iso(moment):
    """ISO 8601 with the club's UTC offset, as schema.org dates want. Naive if the zone is unknown."""
    try:
        from zoneinfo import ZoneInfo
        return moment.replace(tzinfo=ZoneInfo(CLUB_TIMEZONE)).isoformat()
    except Exception:
        return moment.isoformat()


def _calendar_sources(since):
    """Events from the database and published fundraisers that end on or after `since`."""
    items = [events.event_item(row) for row in db['competitions'].find(
        {'date': {'$gte': since - datetime.timedelta(days=1)}}).sort('date', 1)]
    if site().events.show_fundraisers:
        items += events.fundraiser_items(site().fundraisers.entries)
        items += events.history_items(site().fundraisers.history)
    return events.sort_items(i for i in items if i and i['end'] >= since)


def events_jsonld(items):
    """schema.org Event entries for upcoming events that say where they are."""
    general = site().general
    organizer = {'@type': 'SportsTeam', 'name': general.club_name, 'url': _public_url('index')}
    return [{
        '@context': 'https://schema.org',
        '@type': 'Event',
        'name': item['name'],
        'startDate': _club_iso(item['start']),
        'endDate': _club_iso(item['end']),
        'eventStatus': 'https://schema.org/EventScheduled',
        'eventAttendanceMode': 'https://schema.org/OfflineEventAttendanceMode',
        'location': {'@type': 'Place', 'name': item['location'], 'address': item['location']},
        'description': item['details'] or f"{item['label']} with {general.club_name}.",
        'organizer': organizer,
        'url': item['link'] if item['link'].startswith('http') else _public_url('event_page', event_id=item['id']),
    } for item in items if item['source'] == 'event' and item['location']]


@app.route('/events')
def events_page():
    now = club_now()
    today = now.date()
    content = site().events
    year, month = events.parse_month(request.args.get('month'), today)
    first, last = events.grid_bounds(year, month)

    items = _calendar_sources(datetime.datetime.combine(min(first, today), datetime.time()))
    upcoming = [i for i in items if i['end'] >= now][:UPCOMING_LIST_LIMIT]
    on_grid = [i for i in items if i['start'].date() <= last and i['end'].date() >= first]
    if content.show_meetings:
        on_grid += events.meeting_items(site().meeting, first, last, content.meeting_name)

    # The spotlight is the next real event; a fundraiser only when nothing else is coming.
    spotlight = next((i for i in upcoming if i['source'] == 'event'), upcoming[0] if upcoming else None)
    recent = []
    if content.show_recent:
        recent = [events.event_item(row) for row in db['competitions'].find(
            {'date': {'$lt': now}, **events.competitive_query()}).sort('date', -1).limit(RECENT_EVENTS_SHOWN)]
    prev_month, next_month = events.shift_month(year, month, -1), events.shift_month(year, month, 1)
    feed_url = _public_url('events_ics')
    # Signed-in members sign up from the list with one tap: the event page's "Going".
    user = _session_user()
    going_ids = set()
    if user:
        ids = [ObjectId(i['id']) for i in upcoming if i['source'] == 'event' and ObjectId.is_valid(i['id'])]
        going_ids = {str(r['_id']) for r in db['competitions'].find(
            {'_id': {'$in': ids}, f"rsvps.{user['_id']}.status": 'going'}, {'_id': 1})}
    return render_template(
        'events.html', active_page='events', now=now, today=today,
        month_start=datetime.date(year, month, 1), weeks=events.month_weeks(year, month, on_grid, today),
        prev_month='%04d-%02d' % prev_month, next_month='%04d-%02d' % next_month,
        is_this_month=(year, month) == (today.year, today.month),
        upcoming=upcoming, upcoming_groups=events.by_month(upcoming), spotlight=spotlight,
        next_meeting=site_content.next_meeting(site().meeting, now) if content.show_meetings else None,
        kinds=events.kinds_present(on_grid + upcoming), recent=[r for r in recent if r],
        feed_url=feed_url, webcal_url='webcal://' + feed_url.split('://', 1)[-1],
        google_url=lambda item: events.google_url(item, CLUB_TIMEZONE), maps_url=events.maps_url,
        jsonld=events_jsonld(upcoming), signed_in=bool(user), going_ids=going_ids)


def _ics_response(body, filename):
    response = Response(body, mimetype='text/calendar')
    response.headers['Content-Disposition'] = f'inline; filename="{filename}"'
    response.headers['Cache-Control'] = 'public, max-age=900'
    return response


@app.route('/events.ics')
def events_ics():
    """The whole calendar as a feed calendar apps subscribe to and refresh on their own."""
    now = club_now()
    content, general = site().events, site().general
    return _ics_response(events.ics_calendar(
        f'{general.short_name} events', _calendar_sources(now - FEED_HISTORY), request.host, CLUB_TIMEZONE,
        datetime.datetime.now(datetime.timezone.utc),
        meeting=site().meeting if content.show_meetings else None, meeting_name=content.meeting_name,
        meeting_from=(now - FEED_HISTORY).date()), 'events.ics')


@app.route('/events/<event_id>.ics')
def event_ics(event_id):
    """One event, for "Add to calendar" in Apple Calendar, Outlook and the rest."""
    item = events.event_item(_find_by_id('competitions', event_id) or {})
    if not item:
        abort(404)
    return _ics_response(events.ics_calendar(item['name'], [item], request.host, CLUB_TIMEZONE,
                                             datetime.datetime.now(datetime.timezone.utc)), 'event.ics')


# --- One event's page and member RSVPs -------------------------------------------------
# Answers live on the event row as rsvps.<user id> = {status, at}, so deleting an
# event takes its answers with it. Counts are public; who answered is members only.
RSVP_CHOICES = {'going': 'Going', 'maybe': 'Maybe', 'no': "Can't go"}
OTHER_EVENTS_SHOWN = 3


def _event_row_and_item(event_id):
    row = _find_by_id('competitions', event_id)
    return row, events.event_item(row or {})


def rsvp_summary(row, viewer_id=None, with_people=False):
    """{counts, mine, people} for an event row. People (going first, then maybe) only when asked."""
    answers = {uid: a for uid, a in (row.get('rsvps') or {}).items()
               if isinstance(a, dict) and a.get('status') in RSVP_CHOICES}
    counts = {key: sum(a['status'] == key for a in answers.values()) for key in RSVP_CHOICES}
    summary = {'counts': counts, 'mine': (answers.get(viewer_id) or {}).get('status', '') if viewer_id else '',
               'people': []}
    if with_people:
        coming = {uid: a for uid, a in answers.items() if a['status'] != 'no' and ObjectId.is_valid(uid)}
        accounts = db['users'].find({'_id': {'$in': [ObjectId(uid) for uid in coming]}, 'status': {'$ne': 'pending'}},
                                    {'username': 1, 'full_name': 1, 'photo': 1, 'avatar_tone': 1})
        people = [dict(u, status=coming[str(u['_id'])]['status'], at=coming[str(u['_id'])].get('at'))
                  for u in accounts]
        people.sort(key=lambda p: (p['status'] != 'going', p.get('at') or datetime.datetime.min))
        summary['people'] = people
    return summary


def _rsvp_json(summary):
    def person(p):
        photo = real_photo(p.get('photo') or '')
        return {'name': _display_name(p), 'initials': initials(_display_name(p)), 'status': p['status'],
                'photo': get_image_url(photo) if photo else '', 'tone': p.get('avatar_tone') or ''}
    return {'counts': summary['counts'], 'mine': summary['mine'], 'people': [person(p) for p in summary['people']]}


@app.route('/events/<event_id>')
def event_page(event_id):
    row, item = _event_row_and_item(event_id)
    if not item:
        abort(404)
    now = club_now()
    user = _session_user()
    others = [i for i in _calendar_sources(now) if i['source'] == 'event' and i['id'] != item['id']]
    return render_template(
        'event.html', active_page='events', item=item, now=now, today=now.date(),
        rsvp=rsvp_summary(row, str(user['_id']) if user else None, with_people=bool(user)),
        rsvp_open=item['end'] >= now, rsvp_choices=RSVP_CHOICES, signed_in=bool(user),
        others=others[:OTHER_EVENTS_SHOWN],
        google_url=lambda i: events.google_url(i, CLUB_TIMEZONE), maps_url=events.maps_url,
        jsonld=events_jsonld([item]))


def _save_rsvp(row, uid, status):
    """Set one member's answer for an event (an empty status clears it) and return the fresh row."""
    if status:
        update = {'$set': {f'rsvps.{uid}': {'status': status, 'at': _utcnow()}}}
    else:
        update = {'$unset': {f'rsvps.{uid}': ''}}
    db['competitions'].update_one({'_id': row['_id']}, update)
    return db['competitions'].find_one({'_id': row['_id']}) or row


@app.route('/api/events/<event_id>/rsvp', methods=['POST'])
@login_required
def api_event_rsvp(event_id):
    """Set (or with an empty status, clear) the signed-in member's answer for an event."""
    user = _session_user()
    row, item = _event_row_and_item(event_id)
    if not item:
        return _json_error('That event is no longer on the calendar.', 404)
    if item['end'] < club_now():
        return _json_error('That event is over.', 400)
    status = str(_json_body().get('status') or '')
    if status and status not in RSVP_CHOICES:
        return _json_error("Pick going, maybe or can't go.")
    uid = str(user['_id'])
    row = _save_rsvp(row, uid, status)
    return jsonify(_rsvp_json(rsvp_summary(row, uid, with_people=True)))


@app.route('/alumni')
def alumni():
    content = site().alumni
    return render_template('alumni.html', active_page='alumni', view=site_content.alumni_view(content.people),
                           paths=site_content.ALUMNI_PATHS, this_year=club_now().year)


@app.route('/contact')
def contact():
    return render_template('contact.html', active_page='contact')

@app.route('/donate')
def donate():
    # The embed only renders once a campaign id is configured; until then the
    # template shows an email fallback instead of a broken Givebutter frame.
    content = site()
    fundraisers = content.fundraisers
    now = club_now()
    past, raised = (site_content.past_fundraisers(fundraisers.entries, fundraisers.history, now)
                    if fundraisers.show_history else ([], 0))
    return render_template('donate.html', active_page='donate',
                           givebutter_campaign_id=content.donate.givebutter_id,
                           contact_email=content.general.contact_email, sponsors=load_sponsors(),
                           running=site_content.fundraiser_cards(fundraisers.entries, now, site_content.FUNDRAISERS_MAX),
                           past_fundraisers=past, past_raised=raised,
                           spending=site_content.spending_seasons(content.donate.spending)
                           if content.donate.show_spending else [])

# Journey dates are free text; these are the shapes people type into that box.
LOOSE_DATE_FORMATS = ('%Y-%m-%d', '%m/%d/%Y', '%b %d, %Y', '%B %d, %Y', '%b %d %Y', '%B %d %Y',
                      '%b %Y', '%B %Y', '%Y')


def parse_loose_date(text):
    """A journey date like 'Sep 2025', 'January 12, 2026' or '2024' as a datetime, else None."""
    text = re.sub(r'\bSept\b', 'Sep', ' '.join(str(text or '').replace('.', '').split()), flags=re.I)
    for fmt in LOOSE_DATE_FORMATS:
        try:
            return datetime.datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def team_timeline(team):
    """Journey milestones and the team's own events as one dated list (Season Timeline layout).

    Milestones keep the order they were written in: one whose date does not parse
    takes the date of the milestone before it. Events are the team's photo galleries,
    dated (and placed) by the club competition of the same name in that season.
    Events with no matching competition close the list. Built from stored data
    only; team.js adds RobotEvents results to it when a key is configured.
    """
    season = str(team.get('season') or '')
    start_year = int(season[:4]) if season[:4].isdigit() else None
    competitions = {}
    for comp in db['competitions'].find({}, {'name': 1, 'date': 1, 'location': 1}).sort('date', 1):
        when = comp.get('date')
        if not comp.get('name') or not isinstance(when, datetime.datetime):
            continue
        if start_year is not None and int(current_season(when)[:4]) != start_year:
            continue
        competitions.setdefault(comp['name'].strip().lower(), comp)

    items, last = [], None
    for order, milestone in enumerate(team.get('journey') or []):
        last = parse_loose_date(milestone.get('date')) or last
        items.append({'kind': 'milestone', 'when': last, 'order': order, 'label': milestone.get('date') or '',
                      'title': milestone.get('title') or '', 'text': milestone.get('description') or ''})
    for order, event in enumerate(team.get('events') or []):
        name = (event.get('name') or '').strip()
        if not name:
            continue
        comp = competitions.get(name.lower())
        when = comp['date'].replace(tzinfo=None) if comp else None
        items.append({'kind': 'event', 'when': when, 'order': 10_000 + order, 'title': name,
                      'label': f'{when:%b} {when.day}, {when.year}' if when else '',
                      'where': (comp or {}).get('location') or '', 'photos': event.get('photos') or []})

    def key(item):
        if item['when'] is not None:
            return (1, item['when'], item['order'])
        # Undated milestones before any dated one open the list; undated events close it.
        return (0 if item['kind'] == 'milestone' else 2, datetime.datetime.min, item['order'])
    return sorted(items, key=key)


MOSAIC_SIZES = (9, 7, 5, 4)


def team_mosaic(team):
    """Photos for the Magazine layout's mosaic, as (path, event name) pairs, plus how many
    more the team has.

    Taken one event at a time in turn, so the mosaic is not nine shots of one day. The
    count is trimmed to a size the mosaic's grid fills with no holes (9, 7, 5 or 4); a
    team with fewer than 4 photos gets no mosaic.
    """
    queues = [[(p, e['name']) for p in e.get('photos') or []]
              for e in team.get('events') or [] if e.get('name') and e.get('photos')]
    photos = []
    while any(queues):
        for queue in queues:
            if queue:
                photos.append(queue.pop(0))
    size = next((n for n in MOSAIC_SIZES if len(photos) >= n), 0)
    return photos[:size], len(photos) - size if size else 0


def team_layout(team):
    """The layout this team season renders with: its own pick, else the site default.

    Groups pick from their own set of layouts. A stored key that is no longer
    offered falls back too, so removing a layout never breaks a page.
    """
    if is_group(team):
        offered, default, fallback = site_content.GROUP_LAYOUTS, site().teams.group_layout,             site_content.DEFAULT_GROUP_LAYOUT
    else:
        offered, default, fallback = site_content.TEAM_LAYOUTS, site().teams.layout, site_content.DEFAULT_TEAM_LAYOUT
    for key in (team.get('layout'), default):
        if key in offered:
            return key
    return fallback


def goal_status(progress):
    return 'done' if progress >= 100 else 'active' if progress > 0 else 'todo'


def goal_board(team):
    """A group's goals and people, each pointing at the other, for the group layouts.

    Goals get their owners as member dicts; people get the goals they own, leads
    first. An owner id that is no longer on the roster is skipped, so removing a
    member never breaks a goal. `overall` is the mean progress, rounded.
    """
    members = {m.get('member_id'): m for m in team.get('members') or [] if m.get('member_id')}
    goals = []
    for goal in team.get('goals') or []:
        progress = _clamp_percent(goal.get('progress'))
        owners = [members[i] for i in dict.fromkeys(goal.get('owners') or []) if i in members]
        goals.append({'name': goal.get('name') or '', 'note': goal.get('note') or '', 'progress': progress,
                      'status': goal_status(progress), 'owners': owners})
    people = [dict(m, goals=[g for g in goals if any(o is m for o in g['owners'])], lead=_is_leadership(m))
              for m in team.get('members') or []]
    people.sort(key=lambda p: not p['lead'])
    counts = {s: sum(g['status'] == s for g in goals) for s in ('done', 'active', 'todo')}
    return {'goals': goals, 'people': people, 'open': [g for g in goals if not g['owners']],
            'overall': round(sum(g['progress'] for g in goals) / len(goals)) if goals else 0, **counts}


@app.route('/team/<team_number>')
def team_page(team_number):
    _reconcile_profiles()
    docs = list(db['teams'].find({'team_number': team_number}))
    if not docs:
        flash(f"Team {team_number} not found.", "error")
        return redirect(url_for('index'))

    # One document per (team_number, season). Newest season wins unless ?season= names
    # an existing one. Documents predating seasons have no 'season' key and sort last.
    seasons = sorted({d['season'] for d in docs if d.get('season')}, reverse=True)
    requested = request.args.get('season')
    team = next((d for d in docs if d.get('season') == requested), None)
    if team is None:
        team = next((d for d in docs if d.get('season') == seasons[0]), docs[0]) if seasons else docs[0]

    team['_id'] = str(team['_id'])
    # Older or hand-made team documents can lack these; the template reads
    # straight into them, and a missing one turned the page into a 500.
    # setdefault leaves an explicit null in place, so normalise with `or`.
    team['specs'] = team.get('specs') or {}
    # A hidden CAD model is left out entirely: every layout then treats the
    # robot as having no model (photos fill in, or the showcase is skipped).
    if team.get('hide_cad'):
        team.pop('stl_path', None)
    for key in ('members', 'goals', 'journey', 'events'):
        team[key] = team.get(key) or []

    # Photo strips are keyed by event name so team.js can attach them to the
    # matching RobotEvents row without a second lookup.
    raw_photos = {e.get('name'): e.get('photos') or []
                  for e in team['events'] if e.get('name') and e.get('photos')}
    # team.js sets these as img src directly, so resolve them here: a raw
    # `static/...` path would resolve against /team/<n>/ and break.
    event_photos = {name: [get_image_url(p) for p in photos] for name, photos in raw_photos.items()}

    # Fallback for the robot showcase when no CAD model has been uploaded.
    # Kept as stored paths: the template resolves each with get_image_url.
    robot_photos = [p for photos in raw_photos.values() for p in photos][:6]

    team_awards = [] if is_group(team) else list(db['awards'].find({'team_number': team_number}).sort(AWARD_ORDER))
    for award in team_awards:
        # The awards grid builds the icon path from this; a row missing it used to 500 the page.
        award['icon'] = award.get('icon') or AWARD_ICONS[0]
    layout = team_layout(team)
    live_enabled = bool(robotevents.get_token()) and not is_group(team)
    mosaic, mosaic_more = team_mosaic(team) if layout == 'magazine' else ([], 0)
    return render_template('team.html', team=team, team_awards=team_awards,
                           event_photos=event_photos, robot_photos=robot_photos,
                           layout=layout, board=goal_board(team) if is_group(team) else None,
                           award_style=site_content.LAYOUT_AWARD_STYLES.get(layout, 'classic'),
                           timeline=team_timeline(team) if layout == 'timeline' else [],
                           mosaic=mosaic, mosaic_more=mosaic_more,
                           robotevents_url=None if is_group(team) else robotevents.team_url(team_number),
                           seasons=seasons, active_season=team.get('season'),
                           # The newest season usually has no matches yet (a new
                           # season's page goes up before its first event), so it
                           # falls back to the latest season with results. An
                           # older season picked in the switcher stays pinned.
                           matches_season=team.get('season') if seasons and team.get('season') != seasons[0] else None,
                           live_enabled=live_enabled,
                           show_matches=live_enabled and site().teams.show_matches
                           and (layout != 'compact' or site().teams.matches_compact),
                           active_page=team_number)

@app.route('/api/team/<team_number>/live')
def team_live_data(team_number):
    """Live RobotEvents data for the team page's skills, scoreboard and results panels.

    Scoped to one season (?season=, else the team's newest), so "This Season"
    never shows a team's whole history. 204 when there is no token, no matching
    RobotEvents team or season, or nothing to show. The page renders without
    these panels in that case, so this never fails hard.
    """
    docs = list(db['teams'].find({'team_number': team_number}))
    if not docs or is_group(docs[0]):
        return Response(status=204)
    label = request.args.get('season') or max((d['season'] for d in docs if d.get('season')), default=None)
    team = next((d for d in docs if d.get('season') == label), docs[0])
    if not label or not robotevents.get_token():
        return Response(status=204)

    lookup_number = team.get('robotevents_number') or team_number
    try:
        season = robotevents.season_id(db, label)
        if not season:
            return Response(status=204)
        summary = robotevents.team_summary(db, lookup_number, season_id=season)
    except Exception:
        app.logger.exception('Live team data failed for %s', team_number)
        return Response(status=204)

    if not summary:
        return Response(status=204)
    return jsonify(summary)


@app.route('/api/team/<team_number>/scouting')
def team_scouting_data(team_number):
    """The team page's scouting report: rank, record, WP/AP/SP and OPR/DPR/CCWM per event.

    Same rules as team_live_data: one season (?season=, else the team's newest),
    and 204 whenever there is nothing to show, so the page drops the section.
    """
    docs = [d for d in db['teams'].find({'team_number': team_number}) if not is_group(d)]
    if not docs or not robotevents.get_token():
        return Response(status=204)
    label = request.args.get('season') or max((d['season'] for d in docs if d.get('season')), default=None)
    if not label or not _SEASON_LABEL.match(label):
        return Response(status=204)
    team = next((d for d in docs if d.get('season') == label), docs[0])
    try:
        season = robotevents.season_id(db, label)
        report = robotevents.team_scouting(db, team.get('robotevents_number') or team_number, season)
    except Exception:
        app.logger.exception('Scouting report failed for %s', team_number)
        return Response(status=204)
    if not report:
        return Response(status=204)
    return jsonify(report)


@app.route('/safety-quiz')
def safety_quiz():
    return render_template('safety_quiz.html', active_page='safety_quiz')

@app.route('/privacy')
def privacy():
    return render_template('privacy.html', active_page='privacy')

@app.route('/credits')
def credits_page():
    return render_template('credits.html', active_page='credits')

@app.route('/resources')
@role_required('member')
def resources():
    now = club_now()
    hub = site().resources
    week = None
    if hub.show_week:
        meeting = site_content.next_meeting(site().meeting, now)
        competition = next_competition(now)
        week = {'meeting': meeting, 'competition': competition,
                'meeting_today': bool(meeting) and meeting[0].date() == now.date(),
                'meeting_live': bool(meeting) and meeting[0] <= now,
                'days_to_competition': (competition['date'].date() - now.date()).days if competition else None,
                'rosters': _own_rosters()}
    shelves = site_content.resource_shelves(hub.library)
    rows = {r['url']: r for _, _, _, shelf_rows in shelves for r in shelf_rows}
    user = _session_user()
    # "New" means added since this account last opened the hub; a first visit marks nothing.
    seen = user.get('hub_seen')
    new = set() if seen is None else set(rows) - set(seen)
    if seen is None or set(seen) != set(rows):
        db['users'].update_one({'_id': user['_id']}, {'$set': {'hub_seen': list(rows)}})
    # Drawn the same way the sign-in and sign-up routes redraw them.
    attendance = (Markup(render_template('partials/hub_attendance.html', **_attendance_context(user)))
                  if hub.show_attendance else None)
    signups = Markup(render_template('partials/hub_sheets.html', **_sheets_context(user))) if hub.show_sheets else None
    hub_events = (Markup(render_template('partials/hub_events.html', **_events_context(user)))
                  if hub.show_events else None)
    return render_template('resources.html', active_page='resources', week=week, now=now, shelves=shelves,
                           attendance=attendance, signups=signups, hub_events=hub_events,
                           hub_new=new, hub_stars={u for u in user.get('hub_stars') or [] if u in rows},
                           hub_recent=[rows[u] for u in user.get('hub_recent') or [] if u in rows],
                           hub_stars_imported='hub_stars' in user)


@app.route('/resources/skills')
@role_required('member')
def skills_leaderboard_page():
    """The world skills standings, searchable, with our teams marked (static/js/skills-board.js)."""
    seasons = robotevents.leaderboard_seasons(db)
    ours = {(t.get('robotevents_number') or t['team_number']).upper(): t['team_number']
            for t in listed_teams() if not is_group(t)}
    return render_template('skills_leaderboard.html', active_page='resources', seasons=seasons,
                           grades=robotevents.LEADERBOARD_GRADES, ours=ours)


@app.route('/api/skills-leaderboard')
@role_required('member')
def api_skills_leaderboard():
    """One season and grade of the skills standings. 204 when RobotEvents can't be reached."""
    seasons = {s['id'] for s in robotevents.leaderboard_seasons(db)}
    try:
        season = int(request.args.get('season') or 0)
    except ValueError:
        season = 0
    grade = request.args.get('grade') or robotevents.LEADERBOARD_GRADES[0]
    if season not in seasons or grade not in robotevents.LEADERBOARD_GRADES:
        return jsonify({'error': 'Unknown season or grade.'}), 400
    board = robotevents.skills_leaderboard(db, season, grade)
    if not board:
        return Response(status=204)
    response = jsonify(board)
    response.headers['Cache-Control'] = 'private, max-age=300'
    return response


# --- Member Hub: stars and recently opened links, kept on the account ----------------------
HUB_RECENT_KEPT = 6


def _hub_library_urls():
    return {r['url'] for _, _, _, rows in site_content.resource_shelves(site().resources.library) for r in rows}


def _hub_stars_reply(user_id):
    user = db['users'].find_one({'_id': user_id}, {'hub_stars': 1}) or {}
    live = _hub_library_urls()
    return jsonify({'stars': [u for u in user.get('hub_stars') or [] if u in live]})


@app.route('/api/hub/star', methods=['POST'])
@role_required('member')
def api_hub_star():
    """Star or unstar one library link for the signed-in member."""
    body = _json_body()
    url = str(body.get('url') or '')
    if url not in _hub_library_urls():
        return _json_error('That link is no longer in the library.', 404)
    user = _session_user()
    op = '$addToSet' if body.get('on') else '$pull'
    db['users'].update_one({'_id': user['_id']}, {op: {'hub_stars': url}})
    return _hub_stars_reply(user['_id'])


@app.route('/api/hub/stars/import', methods=['POST'])
@role_required('member')
def api_hub_stars_import():
    """Add stars this browser kept before stars lived on the account. Links no longer listed are skipped."""
    urls = _json_body().get('urls')
    live = _hub_library_urls()
    keep = [u for u in dict.fromkeys(urls if isinstance(urls, list) else []) if isinstance(u, str) and u in live]
    user = _session_user()
    db['users'].update_one({'_id': user['_id']}, {'$addToSet': {'hub_stars': {'$each': keep}}})
    return _hub_stars_reply(user['_id'])


@app.route('/api/hub/opened', methods=['POST'])
@role_required('member')
def api_hub_opened():
    """Remember a library link the member opened, newest first, for "Recently opened"."""
    url = str(_json_body().get('url') or '')
    if url not in _hub_library_urls():
        return Response(status=204)
    user = _session_user()
    recent = [url] + [u for u in user.get('hub_recent') or [] if u != url]
    db['users'].update_one({'_id': user['_id']}, {'$set': {'hub_recent': recent[:HUB_RECENT_KEPT]}})
    return Response(status=204)

# --- Member Hub: meeting sign-in/sign-out and volunteer sign-up sheets (api/sheets.py) ---------
# Members sign themselves in and out on meeting days; editors keep the day's sheet,
# sign in or out anyone who forgot, and download it all as CSV. Sign-up sheets
# (bake sales, mostly) are made by editors and filled in by members. Every change
# answers with its section redrawn, so the page swaps it in place.

def _member_names():
    """{user id: display name} for every account that can sign in, looked up once per request."""
    if 'member_names' not in g:
        rows = db['users'].find({'status': {'$nin': ['pending', 'rejected']}}, {'username': 1, 'full_name': 1})
        g.member_names = {str(u['_id']): _display_name(u) for u in rows}
    return g.member_names


def _school_year_start(today):
    return datetime.date(today.year if today.month >= 7 else today.year - 1, 7, 1)


def _can_keep_sheets(user):
    return role_at_least(user.get('role', 'member'), 'editor')


def _attendance_context(user, day=None):
    """Everything the sign-in card (and, for editors, the day's sheet) draws."""
    now = club_now()
    meeting = site().meeting
    uid = str(user['_id'])
    window = sheets.sign_in_window(meeting, now)
    mine = db['attendance'].find_one({'user_id': uid, 'day': now.date().isoformat()}) if window else None
    year_rows = db['attendance'].find({'user_id': uid, 'day': {'$gte': _school_year_start(now.date()).isoformat()}})
    attended, minutes = sheets.member_totals(year_rows, meeting, now)
    context = {'now': now, 'window': window, 'mine': mine,
               'mine_minutes': sheets.minutes_present(mine, window['end'], now) if mine else 0,
               'next_meeting': site_content.next_meeting(meeting, now), 'attended': attended,
               'year_minutes': minutes, 'fmt_minutes': sheets.fmt_minutes, 'keeper': _can_keep_sheets(user)}
    if context['keeper']:
        days = sheets.recent_meeting_days(meeting, now.date())
        day = day or (days[0] if days else now.date())
        if day not in days:
            days = sorted(set(days) | {day}, reverse=True)
        bounds = sheets.meeting_bounds(meeting, day)
        names = _member_names()
        rows = sheets.sheet_rows(db['attendance'].find({'day': day.isoformat()}), names,
                                 bounds[1] if bounds else None, now)
        signed = {r['user_id'] for r in rows}
        context.update(sheet_day=day, sheet_days=days, sheet_rows=rows, sheet_bounds=bounds,
                       sheet_here=sum(r['here'] and not r['forgot'] for r in rows),
                       sheet_others=sorted(((i, n) for i, n in names.items() if i not in signed),
                                           key=lambda p: p[1].lower()))
    return context


def _attendance_reply(user, day=None):
    return jsonify({'html': render_template('partials/hub_attendance.html', **_attendance_context(user, day))})


@app.route('/api/hub/attendance', methods=['POST'])
@role_required('member')
def api_hub_attendance():
    """Sign the member in or out of today's meeting. 'undo' takes back a sign-out."""
    user = _session_user()
    error = _attendance_action(user, str(_json_body().get('action') or ''))
    if error:
        return _json_error(error, 400)
    return _attendance_reply(user)


def _attendance_action(user, action):
    """Sign a member in ('in'), out ('out') or take back a sign-out ('undo') for today. Returns an error or ''."""
    now = club_now()
    if action not in ('in', 'out', 'undo'):
        return 'Sign in or sign out.'
    if not sheets.sign_in_window(site().meeting, now):
        return 'Sign-in is only open around a meeting.'
    uid, day = str(user['_id']), now.date().isoformat()
    row = db['attendance'].find_one({'user_id': uid, 'day': day})
    if action == 'in':
        if not row:
            try:
                db['attendance'].insert_one({'user_id': uid, 'day': day, 'in_at': now, 'out_at': None})
            except DuplicateKeyError:
                pass  # a double tap; the first one counted
    elif action == 'out':
        if not row:
            return 'Sign in first.'
        db['attendance'].update_one({'_id': row['_id']}, {'$set': {'out_at': now}})
    elif row:
        db['attendance'].update_one({'_id': row['_id']}, {'$set': {'out_at': None}})
    refresh_auto_stats()
    return ''


@app.route('/api/hub/attendance/sheet')
@role_required('editor')
def api_hub_attendance_sheet():
    """The sign-in sheet for another meeting day."""
    day = sheets.parse_day(request.args.get('day'))
    if not day or day > club_now().date():
        return _json_error('Pick a meeting day.')
    return _attendance_reply(_session_user(), day)


@app.route('/api/hub/attendance/sheet', methods=['POST'])
@role_required('editor')
def api_hub_attendance_edit():
    """An editor writes the sheet for any day up to today.

    'in' adds one member (user_id) or several (user_ids), with optional in_time and
    out_time ('HH:MM'). 'set' changes a row's times. 'out' signs someone out now
    (or at the meeting's end on a past day), and 'remove' takes the row off.
    """
    user = _session_user()
    body = _json_body()
    now = club_now()
    day = sheets.parse_day(body.get('day'))
    action = str(body.get('action') or '')
    if not day or day > now.date():
        return _json_error('Pick a day up to today.')
    raw_ids = body.get('user_ids') if action == 'in' and isinstance(body.get('user_ids'), list) else [body.get('user_id')]
    uids = list(dict.fromkeys(str(u or '') for u in raw_ids))
    names = _member_names()
    if uids in ([], ['']):
        return _json_error('Pick a member.')
    if any(u not in names for u in uids):
        return _json_error('That member is no longer here.', 404)
    try:
        in_at, out_at = sheets.at_clock(day, body.get('in_time')), sheets.at_clock(day, body.get('out_time'))
    except ValueError:
        return _json_error('Times look like 15:30.')
    if in_at and out_at and out_at < in_at:
        return _json_error('Signed out before signing in? Check the times.')
    # Without times: now on today's sheet, the meeting's own start and end on a past day.
    bounds = sheets.meeting_bounds(site().meeting, day)
    if day == now.date():
        default_in, default_out = now, None
    else:
        noon = datetime.datetime.combine(day, datetime.time(12))
        default_in, default_out = bounds or (noon, noon)
    query = {'day': day.isoformat()}
    if action == 'in':
        start = in_at or default_in
        end = out_at if out_at else (default_out if not in_at else None)
        if end and end < start:
            end = None
        for uid in uids:
            db['attendance'].update_one(dict(query, user_id=uid), {'$setOnInsert': {
                'in_at': start, 'out_at': end, 'by': user['username']}}, upsert=True)
    elif action == 'set':
        if not in_at:
            return _json_error('Give a sign-in time.')
        if not db['attendance'].update_one(dict(query, user_id=uids[0]), {'$set': {
                'in_at': in_at, 'out_at': out_at, 'by': user['username']}}).matched_count:
            return _json_error('That row is gone.', 404)
    elif action == 'out':
        out = now if day == now.date() else (default_out or now)
        db['attendance'].update_one(dict(query, user_id=uids[0]), {'$set': {'out_at': out}})
    elif action == 'remove':
        db['attendance'].delete_one(dict(query, user_id=uids[0]))
    else:
        return _json_error('Sign in, sign out, change times or remove.')
    refresh_auto_stats()
    who = ', '.join(names[u] for u in uids)
    log_activity('attendance', f"{user['username']} {action} {who} for {day.isoformat()}",
                 user=user['username'], details={'day': day.isoformat(), 'user_ids': uids, 'action': action})
    return _attendance_reply(user, day)


@app.route('/hub/attendance.csv')
@role_required('editor')
def hub_attendance_csv():
    """Every sign-in this school year, for a spreadsheet."""
    now = club_now()
    rows = db['attendance'].find({'day': {'$gte': _school_year_start(now.date()).isoformat()}})
    response = Response(sheets.attendance_csv(rows, _member_names(), site().meeting, now), mimetype='text/csv')
    response.headers['Content-Disposition'] = f'attachment; filename="attendance-{now.date().isoformat()}.csv"'
    response.headers['Cache-Control'] = 'no-store'
    return response


# Editors also see this many sheets that already happened, to check who came through.
PAST_SHEETS_SHOWN = 3


def _sheet_card(sheet, names, uid, now):
    roles = sheets.role_view(sheet, names, uid)
    taken, total = sheets.fill(roles)
    return {'id': str(sheet['_id']), 'title': sheet['title'], 'date': sheet['date'], 'location': sheet.get('location'),
            'details': sheet.get('details'), 'roles': roles, 'taken': taken, 'total': total,
            'open': sheets.is_open(sheet, now), 'mine': any(r['mine'] for r in roles),
            'edit': {'title': sheet['title'], 'date': sheet['date'].strftime('%Y-%m-%dT%H:%M'),
                     'location': sheet.get('location') or '', 'details': sheet.get('details') or '',
                     'roles': [{k: r[k] for k in ('key', 'name', 'slots', 'prompt')} for r in sheet['roles']]}}


def _sheets_context(user):
    _sync_bake_sale_sheets()
    now = club_now()
    today = datetime.datetime.combine(now.date(), datetime.time())
    keeper = _can_keep_sheets(user)
    upcoming = list(db['signup_sheets'].find({'date': {'$gte': today}}).sort('date', 1))
    past = list(db['signup_sheets'].find({'date': {'$lt': today}}).sort('date', -1).limit(PAST_SHEETS_SHOWN)) \
        if keeper else []
    names, uid = _member_names(), str(user['_id'])
    return {'sheets': [_sheet_card(s, names, uid, now) for s in upcoming],
            'past_sheets': [_sheet_card(s, names, uid, now) for s in past], 'keeper': keeper,
            'bake_sale_roles': sheets.BAKE_SALE_ROLES, 'limits': sheets,
            'member_choices': sorted(names.items(), key=lambda p: p[1].lower()) if keeper else []}


def _sheets_reply(user):
    return jsonify({'html': render_template('partials/hub_sheets.html', **_sheets_context(user))})


@app.route('/api/hub/sheets', methods=['POST'])
@role_required('editor')
def api_hub_sheet_create():
    user = _session_user()
    fields, error = sheets.clean_sheet(_json_body())
    if error:
        return _json_error(error)
    db['signup_sheets'].insert_one(dict(fields, signups={}, created_by=user['username'], created_at=_utcnow()))
    log_activity('signup_sheet', f"{user['username']} made the sign-up sheet {fields['title']}", user=user['username'])
    return _sheets_reply(user)


@app.route('/api/hub/sheets/<sheet_id>', methods=['POST', 'DELETE'])
@role_required('editor')
def api_hub_sheet_edit(sheet_id):
    """Edit a sheet (people stay on roles that are kept) or delete it with everyone's sign-ups."""
    user = _session_user()
    sheet = _find_by_id('signup_sheets', sheet_id)
    if not sheet:
        return _json_error('That sheet is gone.', 404)
    if request.method == 'DELETE':
        db['signup_sheets'].delete_one({'_id': sheet['_id']})
        _dismiss_bake_sale_sheet(sheet)
        log_activity('signup_sheet', f"{user['username']} deleted the sign-up sheet {sheet['title']}",
                     user=user['username'])
        return _sheets_reply(user)
    fields, error = sheets.clean_sheet(_json_body(), sheet.get('roles') or ())
    if error:
        return _json_error(error)
    keys = {r['key'] for r in fields['roles']}
    signups = {k: v for k, v in (sheet.get('signups') or {}).items() if k in keys}
    db['signup_sheets'].update_one({'_id': sheet['_id']}, {'$set': dict(fields, signups=signups)})
    log_activity('signup_sheet', f"{user['username']} edited the sign-up sheet {fields['title']}",
                 user=user['username'])
    return _sheets_reply(user)


@app.route('/api/hub/sheets/<sheet_id>/signup', methods=['POST'])
@role_required('member')
def api_hub_sheet_signup(sheet_id):
    """Take a spot on a role (with a note, like what you are baking) or give it back.

    Editors can put anyone on a role or take them off (user_id), even after the sheet's day.
    """
    user = _session_user()
    body = _json_body()
    error, status = _sheet_signup(user, _find_by_id('signup_sheets', sheet_id), body.get('role'),
                                  bool(body.get('on')), body.get('note'), str(body.get('user_id') or ''))
    if error:
        return _json_error(error, status)
    return _sheets_reply(user)


def _sheet_signup(user, sheet, role_key, on, note='', other=''):
    """Put someone on a sheet's role (or take them off). Returns (error, HTTP status); error is '' when it worked."""
    if not sheet:
        return 'That sheet is gone.', 404
    role = next((r for r in sheet.get('roles') or () if r['key'] == role_key), None)
    if not role:
        return 'That role is no longer on the sheet.', 404
    uid = str(user['_id'])
    keeper = _can_keep_sheets(user)
    if other and other != uid:
        if not keeper:
            return 'You can only sign yourself up.', 403
        if other not in _member_names():
            return 'That member is no longer here.', 404
        uid = other
    # Editors can still fill in a sheet after its day, to record who really came.
    if not keeper and not sheets.is_open(sheet, club_now()):
        return 'Sign-ups for that sheet are closed.', 400
    path = f"signups.{role['key']}"
    if not on:
        db['signup_sheets'].update_one({'_id': sheet['_id']}, {'$pull': {path: {'user_id': uid}}})
        return '', 200
    note = ' '.join(str(note or '').split())[:sheets.NOTE_MAX]
    # Already on this role: only the note changes.
    if db['signup_sheets'].update_one({'_id': sheet['_id'], f'{path}.user_id': uid},
                                      {'$set': {f'{path}.$.note': note}}).matched_count:
        return '', 200
    # The slot check rides in the filter, so two people racing for the last spot can't both get it.
    taken = db['signup_sheets'].update_one(
        {'_id': sheet['_id'], f"{path}.{role['slots'] - 1}": {'$exists': False}},
        {'$push': {path: {'user_id': uid, 'note': note, 'at': _utcnow()}}})
    if not taken.matched_count:
        return f"{role['name']} is full.", 409
    return '', 200


# --- Member Hub: event sign-ups -------------------------------------------------------------
# One tap signs a member up for an event: it is the "Going" RSVP from the event's
# page, so counts and names match everywhere. Editors add or take off anyone,
# and fill in past events to record who came.
HUB_EVENTS_SHOWN = 6
PAST_EVENTS_SHOWN = 3


def _hub_event(row, uid, now, sheet_ids=None):
    item = events.event_item(row)
    summary = rsvp_summary(row, uid, with_people=True)
    going = [{'user_id': str(p['_id']), 'name': _display_name(p)} for p in summary['people'] if p['status'] == 'going']
    return dict(item, going=going, maybe=summary['counts']['maybe'], mine=summary['mine'], open=item['end'] >= now,
                sheet=(sheet_ids or {}).get(item['id'], ''))


def _events_context(user):
    """The hub's "Sign up for events" carousel: events, plus fundraisers and the sign-up
    sheets that are not tied to an event, so bake sales and volunteering show here too."""
    now = club_now()
    keeper, uid = _can_keep_sheets(user), str(user['_id'])
    upcoming = db['competitions'].find({'date': {'$gte': now - datetime.timedelta(hours=12)}}).sort('date', 1)
    show_sheets = site().resources.show_sheets
    # A bake sale's sign-up is its sheet (bake or sell), so its card points there instead.
    open_sheets = list(db['signup_sheets'].find(
        {'date': {'$gte': now - datetime.timedelta(hours=12)}}).sort('date', 1)) if show_sheets else []
    sheet_ids = {s['event_id']: str(s['_id']) for s in open_sheets if s.get('event_id')}
    shown = [e for e in (_hub_event(r, uid, now, sheet_ids) for r in upcoming if events.event_item(r)) if e['open']]

    entries = site().fundraisers.entries or []
    for item in events.fundraiser_items(entries):
        if item['end'] < now:
            continue
        entry = entries[int(item['id'].split('-')[1])]
        key = f"fundraiser:{entry.get('starts')}"
        shown.append(dict(item, open=True, going=[], maybe=0, mine=None, sheet=sheet_ids.get(key, ''),
                          url=item['link'] or url_for('donate'), goal=entry.get('goal'), raised=entry.get('raised') or 0,
                          bake_sales=[e for e in shown if e['fundraiser'] == item['name']]))
    # Sheets an event or fundraiser card already points at are not shown twice.
    on_cards = {e['sheet'] for e in shown if e['sheet']}
    for sheet in open_sheets:
        if str(sheet['_id']) in on_cards:
            continue
        bake = sheet.get('event_id') or sheets.is_bake_sale(None, sheet.get('title'))
        kind = 'bake_sale' if bake else 'volunteer'
        label, icon = ('Bake sale', 'cake-slice') if kind == 'bake_sale' else ('Volunteering', 'heart-handshake')
        shown.append({'source': 'sheet', 'id': f"sheet-{sheet['_id']}", 'kind': kind, 'label': label, 'icon': icon,
                      'name': sheet['title'], 'start': sheet['date'], 'end': sheet['date'],
                      'location': sheet.get('location') or '', 'details': sheet.get('details') or '',
                      'fundraiser': '', 'open': True, 'going': [], 'maybe': 0, 'mine': None,
                      'sheet': str(sheet['_id']), 'url': f"#sheet-{sheet['_id']}"})
    shown.sort(key=lambda e: e['start'])
    past = []
    if keeper:
        rows = db['competitions'].find({'date': {'$lt': now}}).sort('date', -1).limit(PAST_EVENTS_SHOWN * 2)
        past = [e for e in (_hub_event(r, uid, now) for r in rows if events.event_item(r)) if not e['open']]
    names = sorted(_member_names().items(), key=lambda p: p[1].lower()) if keeper else []
    return {'hub_events': shown[:HUB_EVENTS_SHOWN], 'past_events': past[:PAST_EVENTS_SHOWN], 'keeper': keeper,
            'member_choices': names, 'event_url': lambda e: e.get('url') or url_for('event_page', event_id=e['id'])}


def _events_reply(user):
    return jsonify({'html': render_template('partials/hub_events.html', **_events_context(user))})


@app.route('/api/hub/events/<event_id>', methods=['POST'])
@role_required('member')
def api_hub_event_signup(event_id):
    """Sign up for an event (on) or back out. Editors send user_id to do it for someone, past events too."""
    user = _session_user()
    body = _json_body()
    row, item = _event_row_and_item(event_id)
    if not item:
        return _json_error('That event is no longer on the calendar.', 404)
    uid = str(user['_id'])
    other = str(body.get('user_id') or '')
    keeper = _can_keep_sheets(user)
    if other and other != uid:
        if not keeper:
            return _json_error('You can only sign yourself up.', 403)
        if other not in _member_names():
            return _json_error('That member is no longer here.', 404)
        uid = other
    if not keeper and item['end'] < club_now():
        return _json_error('That event is over.', 400)
    if body.get('on'):
        update = {'$set': {f'rsvps.{uid}': {'status': 'going', 'at': _utcnow()}}}
    else:
        update = {'$unset': {f'rsvps.{uid}': ''}}
    db['competitions'].update_one({'_id': row['_id']}, update)
    if uid != str(user['_id']):
        log_activity('event_signup', f"{user['username']} {'added' if body.get('on') else 'removed'} "
                     f"{_member_names()[uid]} for {item['name']}", user=user['username'])
    return _events_reply(user)


@app.route('/glossary')
@role_required('member')
def glossary():
    return render_template('glossary.html', active_page='glossary')

@app.route('/branding')
@role_required('member')
def branding():
    return render_template('branding.html', active_page='branding')

@app.route('/standards')
@role_required('member')
def standards():
    return render_template('standards.html', active_page='standards')

@app.route('/notebook')
@role_required('member')
def notebook():
    return render_template('notebook.html', active_page='notebook')

# --- New member guide (api/guide.py) ----------------------------------------------------------

def _guide_chapters(user):
    """The chapters this member sees: ones above their role left out, and steps about
    switched-off features (the assistant, public member pages) dropped."""
    role = user.get('role', 'member')
    on = {'assistant': bool(site().assistant.enabled), 'public_pages': _public_pages_allowed()}
    chapters = []
    for chapter in guide.CHAPTERS:
        if chapter.get('role') and not role_at_least(role, chapter['role']):
            continue
        steps = [s if isinstance(s, str) else s[0] for s in chapter['steps'] if isinstance(s, str) or on[s[1]]]
        tour = [_tour_step(s) for s in guide.TOURS[chapter['key']] if on.get(s.get('when'), True)]
        chapters.append(chapter | {'steps': steps, 'tour': tour})
    return chapters


def _tour_step(step):
    """One guided-tour step as the browser needs it: where to go and what to spotlight."""
    url = url_for(step['page'])
    return {'url': url, 'match': step.get('match') or f'^{re.escape(url)}$', 'target': step['target'],
            'title': step['title'], 'text': step['text'], 'nav': step.get('nav') == 'open',
            'optional': bool(step.get('optional'))}


def guide_progress():
    """(chapters done, chapters shown) for the signed-in member, or None when signed out."""
    if 'guide_progress' not in g:
        user = _session_user()
        if not user:
            return None
        keys = {c['key'] for c in _guide_chapters(user)}
        g.guide_progress = (len(keys & set(user.get('guide_done') or [])), len(keys))
    return g.guide_progress


app.jinja_env.globals['guide_progress'] = guide_progress


@app.route('/guide')
@role_required('member')
def guide_page():
    user = _session_user()
    chapters = _guide_chapters(user)
    done = {c['key'] for c in chapters} & set(user.get('guide_done') or [])
    return render_template('guide.html', active_page='guide', chapters=chapters, done=done)


@app.route('/api/guide/tour')
@role_required('member')
def api_guide_tour():
    """The guided tour's chapters and steps for this member (static/js/tour.js)."""
    user = _session_user()
    return jsonify({'chapters': [{'key': c['key'], 'title': c['title'], 'steps': c['tour']}
                                 for c in _guide_chapters(user)],
                    'done': list(user.get('guide_done') or []), 'hub': url_for('resources')})


@app.route('/api/guide/step', methods=['POST'])
@role_required('member')
def api_guide_step():
    """Tick a guide chapter off for the signed-in member, or untick it."""
    body = _json_body()
    key = str(body.get('key') or '')
    if key not in guide.KEYS:
        return _json_error('That chapter is not in the guide.', 404)
    user = _session_user()
    op = '$addToSet' if body.get('done') else '$pull'
    db['users'].update_one({'_id': user['_id']}, {op: {'guide_done': key}})
    saved = db['users'].find_one({'_id': user['_id']}, {'guide_done': 1}) or {}
    return jsonify({'done': saved.get('guide_done') or []})


def _find_login_user(identifier):
    """The account for a typed username or email, matched the way sign-up checks for clashes:
    usernames ignore case and emails are stored lowercase."""
    if not identifier:
        return None
    # An exact username wins, in case two older accounts differ only by case.
    return (db['users'].find_one({'username': identifier})
            or db['users'].find_one({'$or': [
                {'username': re.compile(f'^{re.escape(identifier)}$', re.IGNORECASE)},
                {'email': identifier.lower()}]}))


def _password_ok(user, password):
    if bcrypt.checkpw(password.encode('utf-8'), user['password']):
        return True
    # Resets used to strip spaces before hashing, so try that form too.
    stripped = password.strip()
    return stripped != password and bcrypt.checkpw(stripped.encode('utf-8'), user['password'])


@app.route('/login', methods=['GET', 'POST'])
def login():
    next_url = _safe_next(request.values.get('next'))
    if _current_db_user() is not None:
        return redirect(next_url)
    session.clear()

    if request.method == 'POST':
        identifier = request.form.get('username', '').strip()
        # Not stripped: sign-up and resets store the password exactly as typed.
        password = request.form.get('password', '')
        attempt_key = identifier.lower()
        ip = _client_ip()

        wait = _lockout_minutes(attempt_key, ip)
        if wait:
            error = f'Too many attempts. Try again in {wait} minute{"s" if wait != 1 else ""}.'
            return render_template('login.html', active_page='login', error=error,
                                   next=next_url, username=identifier), 429

        user = _find_login_user(identifier)
        if user and _password_ok(user, password):
            _clear_attempts(attempt_key, ip)
            # Only someone who knows the password learns the account is waiting.
            if user.get('status', 'active') == 'pending':
                return render_template('login.html', active_page='login', next=next_url,
                                       username=identifier,
                                       error='Your account is waiting for an admin to approve it.'), 403
            if next_url == url_for('index'):
                next_url = _start_page_url(user)
            if user.get('totp_secret'):
                return _begin_two_step(user, request.form.get('remember'), next_url)
            _start_session(user, request.form.get('remember'))
            return redirect(next_url)

        _record_attempt(attempt_key, ip)
        return render_template('login.html', active_page='login',
                               error='Invalid credentials. Please try again.',
                               next=next_url, username=identifier), 401

    return render_template('login.html', active_page='login', next=next_url)

# Signed-out session ids kept per user. Sessions last at most 30 days, so this
# only needs to outlive the sign-outs one person makes in that time.
SIGNED_OUT_KEPT = 100
# Signed-in devices listed on the account page; the oldest drop off first.
SESSIONS_KEPT = 20


def _start_session(user, remember):
    session.clear()
    session['user'] = user['username']
    session['role'] = user.get('role', 'member')
    session['session_version'] = user.get('session_version', 0)
    # The session cookie lives in the browser, so clearing it on sign-out does
    # nothing to a copy. This id lets sign-out revoke the session server-side.
    session['sid'] = secrets.token_urlsafe(16)
    session.permanent = bool(remember)
    now = _utcnow()
    session['seen'] = now.timestamp()
    # The device list shows a separate random key, so the page never prints a session id.
    entry = {'sid': session['sid'], 'key': secrets.token_hex(8), 'agent': request.user_agent.string[:300],
             'ip': _client_ip(), 'started': now, 'seen': now, 'version': user.get('session_version', 0),
             'remember': bool(remember)}
    db['users'].update_one({'_id': user['_id']},
                           {'$push': {'sessions': {'$each': [entry], '$slice': -SESSIONS_KEPT}}})


# --- Two-step sign-in ----------------------------------------------------------
# After the password, an account with an authenticator app set up must type a
# code (or a one-time backup code). The half-signed-in state lives in the
# session for a few minutes and carries no access of its own.
TWO_STEP_WINDOW = datetime.timedelta(minutes=5)


def _begin_two_step(user, remember, next_url):
    session.clear()
    session['two_step'] = {'user_id': str(user['_id']), 'remember': bool(remember), 'next': next_url,
                           'at': _utcnow().timestamp()}
    return redirect(url_for('login_two_step'))


def _two_step_user():
    """The account waiting on a code, or None when there is none or it waited too long."""
    pending = session.get('two_step') or {}
    started = pending.get('at')
    if not started or _utcnow().timestamp() - started > TWO_STEP_WINDOW.total_seconds():
        return None
    user = _find_by_id('users', pending.get('user_id'))
    if not user or not user.get('totp_secret') or user.get('status', 'active') != 'active':
        return None
    return user


def _accept_second_factor(user, code):
    """Consume a code or backup code for this user. True when it was valid and unused."""
    step = totp.matching_step(user['totp_secret'], code, after=user.get('totp_last_step'))
    if step is not None:
        # Conditional on the stored step, so two requests can't both spend one code.
        result = db['users'].update_one(
            {'_id': user['_id'], 'totp_last_step': user.get('totp_last_step')},
            {'$set': {'totp_last_step': step}})
        return result.modified_count == 1
    hashed = totp.hash_backup_code(code)
    result = db['users'].update_one({'_id': user['_id'], 'totp_backup': hashed},
                                    {'$pull': {'totp_backup': hashed}})
    if result.modified_count:
        log_activity('two_step_backup_used', f"{user['username']} used a backup code",
                     user=user['username'], details={'username': user['username'],
                                                     'left': len(user.get('totp_backup') or []) - 1})
    return result.modified_count == 1


@app.route('/login/verify', methods=['GET', 'POST'])
def login_two_step():
    user = _two_step_user()
    if user is None:
        session.pop('two_step', None)
        flash('That sign-in took too long. Enter your password again.', 'error')
        return redirect(url_for('login'))
    if request.method == 'GET':
        return render_template('login_verify.html', active_page='login')

    key, ip = f"2fa:{user['username'].lower()}", _client_ip()
    wait = _lockout_minutes(key, ip)
    if wait:
        return render_template('login_verify.html', active_page='login',
                               error=f'Too many tries. Wait {wait} minute{"s" if wait != 1 else ""}.'), 429
    if not _accept_second_factor(user, request.form.get('code', '')):
        _record_attempt(key, ip)
        return render_template('login_verify.html', active_page='login',
                               error="That code didn't work. Check the app and try again."), 401
    _clear_attempts(key, ip)
    pending = session['two_step']
    _start_session(user, pending.get('remember'))
    return redirect(_safe_next(pending.get('next')))


@app.route('/logout', methods=['POST'])
def logout():
    if session.get('user') and session.get('sid'):
        db['users'].update_one({'username': session['user']},
                               {'$push': {'signed_out': {'$each': [session['sid']], '$slice': -SIGNED_OUT_KEPT}},
                                '$pull': {'sessions': {'sid': session['sid']}}})
    session.clear()
    return redirect(url_for('index'))

@app.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    reset = _find_reset(token)
    user = db['users'].find_one({'_id': reset['user_id']}) if reset else None
    if not user:
        resp = render_template('reset_password.html', active_page='login', invalid=True), 400
        return _no_referrer(resp)

    if request.method == 'POST':
        password = request.form.get('password', '')
        confirm = request.form.get('confirm_password', '')
        error = _password_length_error(password)
        if not error and password != confirm:
            error = 'Passwords do not match.'
        if error:
            resp = render_template('reset_password.html', active_page='login', invalid=False, error=error), 400
            return _no_referrer(resp)

        # Atomically consume the token so two concurrent POSTs can't both apply it.
        consumed = db['password_resets'].find_one_and_delete(
            {'token_hash': _hash_token(token), 'created_at': {'$gte': _utcnow() - RESET_TOKEN_TTL}})
        if not consumed:
            resp = render_template('reset_password.html', active_page='login', invalid=True), 400
            return _no_referrer(resp)

        hashed = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt())
        db['users'].update_one({'_id': user['_id']},
                               {'$set': {'password': hashed, 'password_changed': _utcnow()},
                                '$inc': {'session_version': 1}})
        db['password_resets'].delete_many({'user_id': user['_id']})
        _clear_attempts(user['username'].lower())
        if user.get('email'):
            _clear_attempts(user['email'].lower())
        log_activity('password_reset', f'Password reset for {user["username"]}',
                     user=user['username'], details={'username': user['username']})
        flash('Password updated. Sign in with your new password.', 'success')
        return redirect(url_for('login'))

    return _no_referrer(render_template('reset_password.html', active_page='login', invalid=False))

USERNAME_RE = re.compile(r'[A-Za-z0-9_.-]{3,32}')
SIGNUP_RATE_LIMIT = 5
SIGNUP_RATE_WINDOW = datetime.timedelta(hours=1)


def _team_choices():
    """(id, label) for every team, then every group, for the sign-up and approval team pickers."""
    teams = db['teams'].find({}, {'team_number': 1, 'nickname': 1, 'season': 1, 'kind': 1, 'title': 1})
    return [(str(t['_id']), ' '.join(filter(None, [t.get('title') if is_group(t) else t.get('team_number'),
                                                   None if is_group(t) else t.get('nickname'),
                                                   f"({t['season']})" if t.get('season') else None])))
            for t in sorted(teams, key=team_sort_key)]


def _find_by_id(collection, doc_id):
    """The document for a string id, or None for anything malformed or missing."""
    if not doc_id or not ObjectId.is_valid(str(doc_id)):
        return None
    return db[collection].find_one({'_id': ObjectId(str(doc_id))})


def _find_team(team_id):
    return _find_by_id('teams', team_id)


FULL_NAME_MAX = 100


def _validate_account(username, email, password, confirm=None, existing=None, require_email=True,
                      require_password=True):
    """The first problem with these account details, or None. Shared by sign-up and the admin forms.

    When editing (`existing` is the stored user) only changed fields are
    re-checked, so an older account whose name predates the rules can still
    have its email or role changed.
    """
    name_changed = existing is None or username != existing.get('username')
    email_changed = existing is None or email != (existing.get('email') or '').lower()
    if name_changed and not USERNAME_RE.fullmatch(username):
        return 'Pick a username of 3-32 letters, numbers, dots, dashes or underscores.'
    if email_changed and (email or require_email):
        if not _looks_like_email(email) or len(email) > CONTACT_EMAIL_MAX:
            return 'Please enter a valid email address.'
    if password or require_password:
        if _password_length_error(password):
            return _password_length_error(password)
        if confirm is not None and password != confirm:
            return 'Passwords do not match.'
    clash = []
    if name_changed:
        clash.append({'username': re.compile(f'^{re.escape(username)}$', re.IGNORECASE)})
    if email and email_changed:
        clash.append({'email': email})
    if clash:
        query = {'$or': clash}
        if existing is not None:
            query['_id'] = {'$ne': existing['_id']}
        if db['users'].find_one(query):
            return 'That username or email is already registered.'
    return None


def _validate_signup(form):
    if len(form.get('full_name', '').strip()) > FULL_NAME_MAX:
        return f'Your name must be {FULL_NAME_MAX} characters or fewer.'
    return _validate_account(form.get('username', '').strip(), form.get('email', '').strip().lower(),
                             form.get('password', ''), form.get('confirm_password', ''))


@app.route('/signup', methods=['GET', 'POST'])
def signup():
    if _current_db_user() is not None:
        return redirect(url_for('index'))
    teams = _team_choices()
    if request.method == 'GET':
        return render_template('signup.html', active_page='login', teams=teams, form={})

    if rate_limit('signup', _client_ip(), SIGNUP_RATE_LIMIT, SIGNUP_RATE_WINDOW):
        return render_template('signup.html', active_page='login', teams=teams, form=request.form,
                               error='Too many sign-ups from this network. Try again later.'), 429
    error = _validate_signup(request.form)
    if error:
        return render_template('signup.html', active_page='login', teams=teams, form=request.form,
                               error=error), 400

    username = request.form['username'].strip()
    user = {
        'username': username,
        'email': request.form['email'].strip().lower(),
        'password': bcrypt.hashpw(request.form['password'].encode('utf-8'), bcrypt.gensalt()),
        'role': 'member',
        'status': 'pending',
        'created_at': _utcnow(),
    }
    full_name = collapse_whitespace(request.form.get('full_name', ''))
    if full_name:
        user['full_name'] = full_name
    requested = _find_team(request.form.get('requested_team'))
    if requested:
        user['requested_team'] = str(requested['_id'])
    db['users'].insert_one(user)
    log_activity('user_signup', f'{username} requested an account', user=username,
                 details={'username': username})
    return render_template('signup.html', active_page='login', submitted=True, teams=teams, form={})


# --- Club numbers ---------------------------------------------------------------
# The homepage shows four numbers. Each can be typed in ("manual") or follow
# the database ("auto"). The live counts are cached on the global_stats
# document, so the homepage still reads a single document.

STAT_FIELDS = ('teams_count', 'members_count', 'awards_count', 'hours_built')
AUTO_STAT_FIELDS = ('teams_count', 'members_count', 'awards_count', 'hours_built')
# Hours only count from the sign-in sheet, so a typed total that includes earlier
# seasons is expected to differ and is not flagged on the dashboard.
DRIFT_STAT_FIELDS = ('teams_count', 'members_count', 'awards_count')
STAT_LIMITS = {'teams_count': 999, 'members_count': 9_999, 'awards_count': 9_999, 'hours_built': 1_000_000}
STAT_LABELS = {'teams_count': 'Teams', 'members_count': 'Members', 'awards_count': 'Awards',
               'hours_built': 'Hours built'}


def _newest_season_docs(query=None):
    """One team document per team number: the newest season (a missing season sorts oldest)."""
    newest = {}
    for team in db['teams'].find(query or {}, {'team_number': 1, 'season': 1, 'members': 1, 'nickname': 1,
                                               'hidden': 1, 'kind': 1, 'title': 1,
                                               'robotevents_number': 1, 'since': 1, 'hero_image': 1}):
        number = team.get('team_number')
        if number and (number not in newest
                       or (team.get('season') or '') > (newest[number].get('season') or '')):
            newest[number] = team
    return newest


def attendance_hours():
    """Whole member-hours on the meeting sign-in sheet: every row signed both in and out."""
    seconds = 0
    for row in db['attendance'].find({'in_at': {'$ne': None}, 'out_at': {'$ne': None}}, {'in_at': 1, 'out_at': 1}):
        if row['out_at'] > row['in_at']:
            seconds += (row['out_at'] - row['in_at']).total_seconds()
    return int(seconds // 3600)


def compute_auto_stats():
    """Live club numbers: listed robot teams, people on current rosters, club award totals and sign-in hours.

    Groups aren't teams, but their people count; someone on a team and in Media counts once.
    """
    current = _newest_season_docs({'hidden': {'$ne': True}})
    awards = db['awards'].find({'team_number': {'$exists': False}}, {'count': 1})
    people = {str(m.get('user_id') or '') or m.get('member_id') or id(m)
              for t in current.values() for m in t.get('members') or []}
    return {
        'teams_count': sum(not is_group(t) for t in current.values()),
        'members_count': len(people),
        'awards_count': sum(int(a.get('count') or 0) for a in awards),
        'hours_built': attendance_hours(),
    }


def refresh_auto_stats():
    """Recount the live numbers after anything that changes teams, rosters or awards."""
    try:
        auto = compute_auto_stats()
        db['site_metadata'].update_one({'_id': 'global_stats'}, {'$set': {'auto': auto}}, upsert=True)
        return auto
    except Exception:
        logger.exception('Could not refresh the automatic club numbers')
        return None


def public_stats(doc):
    """The homepage numbers: typed-in values, or the live count for fields set to auto."""
    doc = doc or {}
    modes, auto = doc.get('modes') or {}, doc.get('auto') or {}
    return {f: int((auto if modes.get(f) == 'auto' else doc).get(f) or 0) for f in STAT_FIELDS}


def monthly_stat_changes(current, today=None):
    """How far each live number moved since the first dashboard visit this month.

    The first visit of a month stores a snapshot; later visits compare against
    it. Summing the activity log instead double-counted any change an admin
    also typed into the stats by hand.
    """
    today = today or _utcnow()
    key = f"stats_snapshot_{today:%Y-%m}"
    db['site_metadata'].update_one({'_id': key}, {'$setOnInsert': dict(current)}, upsert=True)
    snapshot = db['site_metadata'].find_one({'_id': key}) or {}
    return {f: current.get(f, 0) - snapshot.get(f, current.get(f, 0)) for f in current}


MESSAGES_SHOWN = 200
SUBSCRIBERS_SHOWN = 500


def _message_counts():
    counts = {'new': 0, 'read': 0, 'archived': 0}
    for row in db['contact_messages'].aggregate([{'$group': {'_id': {'$ifNull': ['$status', 'new']},
                                                             'n': {'$sum': 1}}}]):
        counts[row['_id']] = counts.get(row['_id'], 0) + row['n']
    counts['total'] = sum(counts.values())
    return counts


def _attention_items(pending, counts, past_events, upcoming, teams, stats_doc, auto, users=(),
                     awards=(), team_awards=()):
    """Short to-do list for the Overview tab: each item says what is off and where to fix it."""
    items = []

    def add(icon, text, tab, action, tone='info', target='', href=''):
        items.append({'icon': icon, 'text': text, 'tab': tab, 'action': action, 'tone': tone, 'target': target,
                      'href': href})

    me = next((u for u in users if u['username'] == session.get('user')), None)
    if me and not me.get('two_step'):
        add('shield-alert', 'Your admin account has no two-step sign-in', '', 'Turn it on', 'alert',
            href=url_for('account', _anchor='two-step'))

    def plural(n, word):
        return f'{n} {word}{"s" if n != 1 else ""}'

    def names(numbers):
        return ', '.join(numbers[:3]) + (' and more' if len(numbers) > 3 else '')

    if pending:
        add('user-check', f'{plural(len(pending), "sign-up")} waiting for approval', 'users', 'Review', 'alert',
            'approvals')
    if counts.get('new'):
        add('mail', f'{plural(counts["new"], "unread message")}', 'messages', 'Read', 'alert')
    if not upcoming:
        add('calendar-plus', 'No upcoming events, so the homepage countdown says TBD', 'events', 'Add one',
            target='event_form')
    if past_events:
        add('calendar-x', f'{plural(len(past_events), "past event")} still stored', 'events', 'Tidy up',
            target='past-events')
    unnamed = [t['team_number'] for t in teams if not t.get('nickname')]
    if unnamed:
        add('bot', f'{names(unnamed)} {"has" if len(unnamed) == 1 else "have"} no nickname yet', 'teams', 'Edit')
    empty = [t['team_number'] for t in teams if not t.get('members')]
    if empty:
        add('users', f'{names(empty)} {"has" if len(empty) == 1 else "have"} an empty roster', 'users',
            'Add people', target='roster')
    modes = stats_doc.get('modes') or {}
    drift = [STAT_LABELS[f].lower() for f in DRIFT_STAT_FIELDS
             if modes.get(f) != 'auto' and auto and stats_doc.get(f, 0) != auto.get(f, 0)]
    if drift:
        listed = drift[0] if len(drift) == 1 else ', '.join(drift[:-1]) + ' and ' + drift[-1]
        add('hash', f'Homepage {listed} {"differs" if len(drift) == 1 else "differ"} from the live count',
            'overview', 'Check',
            target='homepage-numbers')
    # The club totals and each team's counters are typed in separately, so the Achievements
    # page can say "3 awards won" above five teams that each show none.
    club_total = sum(int(a.get('count') or 0) for a in awards)
    team_total = sum(int(a.get('count') or 0) for a in team_awards)
    if club_total != team_total:
        add('trophy', f'The club has {plural(club_total, "award")} but its teams\' own counts add up to '
            f'{team_total}', 'awards', 'Check')
    return items


# The fundraiser lists live in the admin Events tab; the site editor keeps how the homepage shows them.
FUNDRAISER_LIST_KEYS = ('fundraisers.entries', 'fundraisers.history')
# Sheets that already happened stay in the admin Events tab a while, to check who came.
ADMIN_PAST_SHEETS_SHOWN = 6


def _admin_sheet_row(sheet, names):
    roles = sheets.role_view(sheet, names, '')
    taken, total = sheets.fill(roles)
    return {'_id': str(sheet['_id']), 'title': sheet['title'], 'location': sheet.get('location') or '',
            'details': sheet.get('details') or '', 'date_str': sheet['date'].strftime('%Y-%m-%dT%H:%M'),
            'roles': roles, 'taken': taken, 'total': total,
            'people': len({p['user_id'] for r in roles for p in r['people']})}


# Kinds the admin Events tab can make, in the order its picker shows them. Event kinds go on the
# calendar; a volunteer sign-up is a Member Hub sheet; a fundraiser is a Site settings entry.
PLAN_KINDS = {**events.KINDS,
              'volunteer': ('Volunteering', 'heart-handshake'),
              'fundraiser': ('Fundraiser', 'piggy-bank')}
PLAN_HINTS = {
    'competition': 'Goes on the events page and drives the homepage countdown.',
    'scrimmage': 'Goes on the events page and counts toward the homepage countdown.',
    'outreach': 'Goes on the events page: demos, school visits, community days.',
    'club': 'Goes on the events page: socials, kickoffs, end-of-season parties.',
    'bake_sale': 'Goes on the events page and gets a Baker and Seller sign-up sheet in the Member Hub.',
    'volunteer': 'A sign-up sheet in the Member Hub with Volunteer slots. It stays off the public calendar.',
    'fundraiser': 'Shows on the homepage, the Donate page and the events calendar. Add a photo and button below.',
}


def _month_label(day):
    return day.strftime('%B %Y')


def _fundraiser_agenda(entries, today):
    """Fundraisers still running or coming up, as agenda rows. `index` is its place in the list."""
    rows = []
    for index, entry in enumerate(entries or ()):
        start = events._moment(entry.get('starts'))
        if not start or not entry.get('name'):
            continue
        end = events._moment(entry.get('ends'))
        if (end or start) < today:
            continue
        goal, raised = entry.get('goal'), entry.get('raised')
        rows.append({'index': index, 'name': entry['name'], 'location': entry.get('location') or '',
                     'start': start, 'end': end, 'hidden': bool(entry.get('hidden')),
                     'goal': goal, 'raised': raised,
                     'when': _short_when(start) + (f' – {_short_when(end)}' if end else '')})
    return rows


def _short_when(moment):
    return moment.strftime('%a %b ') + str(moment.day) + moment.strftime(' · %I:%M %p').replace(' 0', ' ')


def _events_panel_context():
    """What the admin Events tab draws: one agenda of everything the club has planned.

    Events, the Member Hub's sign-up sheets and the fundraisers each keep their own storage
    (so the hub, homepage and Donate page read them as before), but the tab merges them into
    one list by date. A bake sale's sheet rides on its event's row instead of a row of its own.
    """
    now = club_now()
    today = datetime.datetime.combine(now.date(), datetime.time())
    names = _member_names()
    _sync_bake_sale_sheets()

    upcoming, past = [], []
    for c in db['competitions'].find().sort('date', 1):
        c['_id'] = str(c['_id'])
        if isinstance(c.get('date'), datetime.datetime):
            c['date_str'] = c['date'].strftime('%Y-%m-%dT%H:%M')
            (upcoming if c['date'] >= now else past).append(c)
        else:
            c['date_str'] = ''
            past.append(c)

    sheet_rows = [_admin_sheet_row(s, names) | {'event_id': s.get('event_id') or '', 'date': s['date']}
                  for s in db['signup_sheets'].find({'date': {'$gte': today}}).sort('date', 1)]
    old_sheets = [_admin_sheet_row(s, names) | {'event_id': s.get('event_id') or '', 'date': s['date']}
                  for s in db['signup_sheets'].find({'date': {'$lt': today}}).sort('date', -1)
                  .limit(ADMIN_PAST_SHEETS_SHOWN)]
    by_source = {s['event_id']: s for s in sheet_rows + old_sheets if s['event_id']}

    fundraisers = site_content.SECTION_MAP['fundraisers']
    entries = site_content.merged(_site_view_overrides())['fundraisers'].get('entries') or []
    funds = _fundraiser_agenda(entries, today)

    agenda = []
    for c in upcoming:
        c['sheet'] = by_source.pop(c['_id'], None)
        agenda.append({'type': 'event', 'kind': events.kind_of(c), 'start': c['date'], 'row': c})
    for f in funds:
        f['bake_sales'] = [c['name'] for c in upcoming
                           if events.kind_of(c) == 'bake_sale' and c.get('fundraiser') == f['name']]
        f['sheet'] = by_source.pop(f'fundraiser:{entries[f["index"]].get("starts")}', None)
        agenda.append({'type': 'fundraiser', 'kind': 'fundraiser', 'start': f['start'], 'row': f})
    unclaimed = {id(s) for s in by_source.values()}
    for s in sheet_rows:
        if not s['event_id'] or id(s) in unclaimed:
            agenda.append({'type': 'sheet', 'kind': 'volunteer' if not s['event_id'] else 'bake_sale',
                           'start': s['date'], 'row': s})
    agenda.sort(key=lambda item: item['start'])
    for item in agenda:
        item['month'] = _month_label(item['start'])

    # Already happened: events and sheets together, newest first. Undated events sit last.
    history = [{'type': 'event', 'kind': events.kind_of(c), 'start': c.get('date'), 'row': c} for c in past]
    for c in past:
        c['sheet'] = by_source.pop(c['_id'], None)
    loose = {id(s) for s in by_source.values()}
    history += [{'type': 'sheet', 'kind': 'volunteer' if not s['event_id'] else 'bake_sale', 'start': s['date'],
                 'row': s} for s in old_sheets if not s['event_id'] or id(s) in loose]
    history.sort(key=lambda item: item['start'] or datetime.datetime.min, reverse=True)

    # The fundraiser list is still drawn with the site editor's own controls, for photos,
    # buttons, pins and the track record, so it saves and checks exactly as in Site settings.
    editor = _site_editor_context((fundraisers,))
    editor.pop('sections')
    present = {item['kind'] for item in agenda}
    return {**editor, 'fundraiser_section': fundraisers,
            'fundraiser_fields': [f for f in fundraisers.fields if f'fundraisers.{f.key}' in FUNDRAISER_LIST_KEYS],
            'can_pick_group': False,
            'agenda': agenda, 'history': history, 'upcoming': upcoming,
            'past_events': past, 'plan_kinds': PLAN_KINDS, 'plan_hints': PLAN_HINTS,
            'agenda_kinds': [(k, v) for k, v in PLAN_KINDS.items() if k in present],
            'can_plan_fundraiser': _can_edit_fundraisers(),
            'fundraiser_choices': _fundraiser_choices(),
            'all_fundraisers': _fundraiser_choices(upcoming_only=False),
            'event_kinds': events.KINDS, 'kind_of': events.kind_of,
            'event_locations': sorted({c['location'] for c in db['competitions'].find(
                {'location': {'$nin': [None, '']}}, {'location': 1})}),
            'sheets': sheet_rows, 'past_sheets': old_sheets, 'sheet_limits': sheets}


def _can_edit_fundraisers():
    try:
        _check_site_access(*_site_field('fundraisers.entries'))
    except UserFacingError:
        return False
    return True


@app.route('/admin')
@role_required('editor')
def admin_dashboard():
    # Editors get the Events tab (events and sign-up sheets); everything else is for admins.
    if not role_at_least(_session_user().get('role', 'member'), 'admin'):
        return render_template('admin.html', active_page='admin', admin_access=False, team_awards=[],
                               **_events_panel_context())

    _ensure_member_ids()
    _reconcile_profiles()
    _ensure_award_order()
    auto = refresh_auto_stats() or {}
    stats_doc = db['site_metadata'].find_one({'_id': 'global_stats'}) or {}
    stats = public_stats(stats_doc)
    modes = stats_doc.get('modes') or {}

    panel = _events_panel_context()
    upcoming, past = panel['upcoming'], panel['past_events']

    live = dict(auto, events_count=len(upcoming))
    monthly_changes = monthly_stat_changes(live)

    all_users = [dict(u, _id=str(u['_id']), role=u.get('role', 'member'), email=u.get('email', ''),
                      status=u.get('status', 'active'))
                 for u in db['users'].find({}, {'username': 1, 'email': 1, 'role': 1, 'status': 1, 'full_name': 1,
                                                'requested_team': 1, 'created_at': 1, 'photo': 1,
                                                'avatar_tone': 1, 'totp_secret': 1}).sort('username', 1)]
    for u in all_users:
        # Only whether it is on; the secret itself never reaches a template.
        u['two_step'] = bool(u.pop('totp_secret', None))
    users = [u for u in all_users if u['status'] == 'active']
    pending_users = [u for u in all_users if u['status'] == 'pending']
    for u in pending_users:
        created = u.get('created_at')
        u['requested_ago'] = get_time_ago(created) if created else ''

    teams = []
    for t in db['teams'].find().sort([('team_number', 1), ('season', -1)]):
        t['_id'] = str(t['_id'])
        t['members'] = t.get('members') or []
        for m in t['members']:
            if m.get('user_id'):
                m['user_id'] = str(m['user_id'])
        teams.append(t)
    current_ids = {str(t['_id']) for t in _newest_season_docs().values()}
    for t in teams:
        t['is_current'] = t['_id'] in current_ids
    current_teams = sorted((t for t in teams if t['is_current']), key=team_sort_key)
    current_robot_teams = [t for t in current_teams if not is_group(t)]

    # Roster board: one column per team's current season, then every active account not on a roster.
    usernames = {u['_id']: u['username'] for u in users}
    rostered = {str(m.get('user_id')) for t in teams if t['is_current'] for m in t['members'] if m.get('user_id')}
    board, claimable = [], []
    for t in current_teams:
        cards = []
        for m in t['members']:
            card = _card(m)
            card['username'] = usernames.get(card['user_id'], '')
            cards.append(card)
            if not card['user_id']:
                claimable.append((card['member_id'], f"{_team_label(t)} · {card['name']}"))
        board.append({'_id': t['_id'], 'label': _team_label(t), 'group': is_group(t),
                      'nickname': '' if is_group(t) else t.get('nickname') or '',
                      'hidden': bool(t.get('hidden')), 'cards': cards})
    unassigned = [u for u in users if u['_id'] not in rostered]
    team_choices = [(b['_id'], b['label']) for b in board if not b['group']]
    group_choices = [(b['_id'], b['label']) for b in board if b['group']]
    # For the Move-to menus: which groups each person is already in, and their robot team.
    group_members = {b['_id']: {c['user_id'] for c in b['cards'] if c['user_id']} for b in board if b['group']}
    robot_team_of = {c['user_id']: b['_id'] for b in board if not b['group'] for c in b['cards'] if c['user_id']}

    link_team_award_categories()
    all_awards = [dict(a, _id=str(a['_id'])) for a in db['awards'].find().sort(AWARD_ORDER)]
    global_awards = [a for a in all_awards if 'team_number' not in a]
    team_awards = [{k: a.get(k) for k in ('_id', 'team_number', 'title', 'icon', 'count')}
                   for a in all_awards if 'team_number' in a]

    messages = []
    for m in db['contact_messages'].find().sort('created_at', -1).limit(MESSAGES_SHOWN):
        m['_id'] = str(m['_id'])
        created = m.get('created_at')
        m['display_date'] = created.strftime('%b %d, %Y @ %I:%M %p') if created else ''
        m['ago'] = get_time_ago(created) if created else ''
        m['status'] = m.get('status', 'new')
        messages.append(m)
    message_counts = _message_counts()
    subscriber_count = db['newsletter_subscribers'].count_documents({})
    subscribers = [dict(s, _id=str(s['_id'])) for s in db['newsletter_subscribers'].find(
        {}, {'email': 1, 'created_at': 1}).sort('created_at', -1).limit(SUBSCRIBERS_SHOWN)]

    activities, more_activity = activity_page()
    overrides = _site_overrides()
    changed = {f'{sec}.{f}' for sec, fields in overrides.items() for f in fields or {}}
    site_summary = [{'key': page.key, 'title': page.title, 'icon': page.icon, 'blurb': page.blurb,
                     'custom': len(changed & set(page.keys()))} for page in site_content.GROUPED_PAGES]
    announcement = site_content.merged(overrides)['announcement']
    reset_link = session.pop('_generated_reset_link', None)
    reset_link_user = session.pop('_generated_reset_link_user', None)

    return render_template(
        'admin.html', active_page='admin', admin_access=True, **panel,
        stats=stats, stats_doc=stats_doc, modes=modes, auto=auto, live=live, monthly_changes=monthly_changes,
        stat_fields=STAT_FIELDS, auto_stat_fields=AUTO_STAT_FIELDS, stat_labels=STAT_LABELS,
        stat_limits=STAT_LIMITS,
        attention=_attention_items(pending_users, message_counts, past, upcoming, current_robot_teams,
                                   stats_doc, auto, users, awards=global_awards, team_awards=team_awards),
        users=users, pending_users=pending_users, board=board, unassigned=unassigned,
        team_choices=team_choices, group_choices=group_choices, group_members=group_members,
        robot_team_of=robot_team_of, claimable=claimable,
        teams=teams, current_teams=current_teams, next_season=season_options()[0],
        awards=global_awards, team_awards=team_awards, award_icons=AWARD_ICONS, award_borders=AWARD_BORDERS,
        award_icon_label=award_icon_label,
        sponsors=load_sponsors(), sponsor_tiers=SPONSOR_TIERS,
        messages=messages, message_counts=message_counts, messages_shown=MESSAGES_SHOWN,
        subscriber_count=subscriber_count, subscribers=subscribers, subscribers_shown=SUBSCRIBERS_SHOWN,
        activities=activities, more_activity=more_activity, activity_groups=ACTIVITY_GROUPS,
        site_summary=site_summary, announcement=announcement,
        announcement_on=site_content.announcement_live(announcement, club_now()),
        reset_link=reset_link, reset_link_user=reset_link_user,
        team_number_suggestions=next_team_numbers(t.get('team_number') for t in teams if not is_group(t)))


def next_team_numbers(numbers):
    """The next free letter for each club number in use: 77628A and 77628B suggest 77628C."""
    taken = {str(n).upper() for n in numbers if n}
    suggestions = []
    for prefix in sorted({re.sub(r'[A-Z]+$', '', n) for n in taken} - {''}):
        free = next((prefix + c for c in string.ascii_uppercase if prefix + c not in taken), None)
        if free:
            suggestions.append(free)
    return suggestions

def parse_event_date(value):
    try:
        return datetime.datetime.strptime((value or '').strip(), '%Y-%m-%dT%H:%M')
    except ValueError:
        raise UserFacingError('Enter a valid event date and time.') from None


EVENT_TEXT_MAX = 200


def _event_kind(value):
    if value not in events.KINDS:
        raise UserFacingError('Pick an event type from the list.')
    return value


def _admin_redirect(tab):
    return redirect(url_for('admin_dashboard', _anchor=tab))


def _sync_bake_sale_sheets():
    """Give every upcoming bake sale its Baker and Seller sign-up sheet in the Member Hub.

    Bake sales are events of that type or named like one, and fundraisers named like one
    (sheets.bake_sale_sources). Runs whenever the hub or the admin Events tab is drawn, so
    bake sales scheduled any way, or before this existed, get a sheet. A sheet follows its
    bake sale's name, time and place; one an editor deleted stays deleted (sheet_dismissals).
    Returns the titles of the sheets it made.
    """
    today = datetime.datetime.combine(club_now().date(), datetime.time())
    sources = sheets.bake_sale_sources(db['competitions'].find({'date': {'$gte': today}}),
                                       site().fundraisers.entries, today)
    linked = list(db['signup_sheets'].find({'event_id': {'$exists': True}, 'date': {'$gte': today}}))
    dismissed = {d['_id'] for d in db['sheet_dismissals'].find({'_id': {'$in': list(sources)}})} if sources else set()
    new, updates, deletes = sheets.reconcile_bake_sales(sources, linked, dismissed)
    for sheet_id, fields in updates.items():
        db['signup_sheets'].update_one({'_id': sheet_id}, {'$set': fields})
    if deletes:
        db['signup_sheets'].delete_many({'_id': {'$in': deletes}})
    for fields in new:
        # The filter stops two page loads at once from both making the sheet.
        made = db['signup_sheets'].update_one({'event_id': fields['event_id']},
                                              {'$setOnInsert': dict(fields, created_by='', created_at=_utcnow())},
                                              upsert=True)
        if made.upserted_id:
            log_activity('signup_sheet', f"Made the sign-up sheet {fields['title']} for the bake sale", user='System')
    return [f['title'] for f in new]


def _dismiss_bake_sale_sheet(sheet):
    """An editor deleted a bake sale's sheet on purpose: don't make it again."""
    if sheet.get('event_id'):
        db['sheet_dismissals'].update_one({'_id': sheet['event_id']}, {'$set': {'at': _utcnow()}}, upsert=True)


@app.route('/admin/add-event', methods=['POST'])
@role_required('editor')
def admin_add_event():
    """The Events tab's one "Plan something" form: every kind is made here.

    Calendar kinds go to the competitions collection (a bake sale gets its sheet from
    _sync_bake_sale_sheets), volunteering becomes a Member Hub sheet, and a fundraiser is
    added to the Site settings list, into the draft while drafting.
    """
    form = request.form
    kind = form.get('kind') or events.DEFAULT_KIND
    try:
        if kind == 'fundraiser':
            name = _add_fundraiser(form)
            flash(f'Added {name}. Give it a photo and a button under Fundraiser details.', 'success')
        elif kind == 'volunteer':
            name = _add_sheet(form, 'volunteer')
            flash(f"Added {name}. Members can sign up for it in {site().resources['hero_title']}.", 'success')
        else:
            flash(_event_added(_add_event(form, kind)), 'success')
    except (UserFacingError, site_content.ContentError) as e:
        flash(str(e), 'error')
    except Exception:
        logger.exception('Error adding %s', kind)
        flash('That could not be added. The details were logged for the site maintainer.', 'error')
    return _admin_redirect('events')


def _add_event(form, kind, prefix=''):
    """Insert one calendar event from a form. `prefix` reads the older comp_* field names."""
    get = (lambda key: form.get(f'comp_{key}')) if prefix else (lambda key: form.get(key))
    event = {
        'name': _clean_text(get('name'), EVENT_TEXT_MAX, 'Event name', required=True),
        'location': _clean_text(get('location'), EVENT_TEXT_MAX, 'Location'),
        'date': parse_event_date(get('date')),
        'kind': _event_kind(kind),
    }
    link = _clean_url(get('link'), 'Event link')
    if link:
        event['link'] = link
    details = _clean_text(get('details'), events.DETAILS_MAX, 'Details')
    if details:
        event['details'] = details
    fundraiser = _bake_sale_fundraiser(get('fundraiser')) if event['kind'] == 'bake_sale' else ''
    if fundraiser:
        event['fundraiser'] = fundraiser
    db['competitions'].insert_one(event)
    _sync_bake_sale_sheets()
    log_activity('competition_add', f'Added new competition: {event["name"]}',
                 details={'name': event['name'], 'location': event['location'],
                          'date': event['date'].strftime('%Y-%m-%d %H:%M')})
    return event


def _fundraiser_entries():
    """The fundraiser list as this request sees it (the draft while drafting)."""
    return site_content.merged(_site_view_overrides())['fundraisers'].get('entries') or []


def _fundraiser_choices(upcoming_only=True):
    """Names of the fundraisers a bake sale can raise money for: running or coming up, by default."""
    today = datetime.datetime.combine(club_now().date(), datetime.time())
    names = []
    for entry in _fundraiser_entries():
        start = events._moment(entry.get('starts'))
        end = events._moment(entry.get('ends')) or start
        if entry.get('name') and start and (not upcoming_only or end >= today) and entry['name'] not in names:
            names.append(entry['name'])
    return names


def _bake_sale_fundraiser(value):
    """A bake sale's fundraiser: empty, or the name of one in the fundraiser list."""
    value = ' '.join(str(value or '').split())
    if value and value not in _fundraiser_choices(upcoming_only=False):
        raise UserFacingError('Pick a fundraiser from the list.')
    return value


def _event_added(event):
    if event['kind'] == 'bake_sale':
        return f'Added {event["name"]}. Members can sign up to bake or sell in {site().resources["hero_title"]}.'
    return f'Added {event["name"]}.'


def _add_sheet(form, kind):
    """Make a Member Hub sign-up sheet with the starting roles of `kind`; returns its title."""
    user = _session_user()
    _label, roles = sheets.SHEET_KINDS.get(kind, sheets.SHEET_KINDS['bake_sale'])
    fields, error = sheets.clean_sheet({
        'title': form.get('name'), 'date': form.get('date'),
        'location': form.get('location'), 'details': form.get('details'),
        'roles': [dict(r) for r in roles]})
    if error:
        raise UserFacingError(error)
    db['signup_sheets'].insert_one(dict(fields, signups={}, created_by=user['username'], created_at=_utcnow()))
    log_activity('signup_sheet', f"{user['username']} made the sign-up sheet {fields['title']}", user=user['username'])
    return fields['title']


def _add_fundraiser(form):
    """Add a fundraiser to the Site settings list; returns its name."""
    section, field = _site_field('fundraisers.entries')
    _check_site_access(section, field)
    current = site_content.merged(_site_view_overrides())['fundraisers'].get('entries') or []
    goal = (form.get('goal') or '').strip().replace(',', '').lstrip('$')
    if goal and not goal.isdigit():
        raise UserFacingError('The goal must be a whole number of dollars.')
    entry = {'name': form.get('name'), 'starts': form.get('date'), 'ends': form.get('ends') or '',
             'location': form.get('location') or '', 'description': form.get('details') or '',
             'goal': int(goal) if goal else None}
    try:
        value = site_content.clean_value(field, [*current, entry])
    except site_content.ContentError as e:
        # Only the new row can be wrong, so drop the "Entry 4:" the list check puts in front.
        raise UserFacingError(str(e).split(': ', 1)[-1]) from None
    _store_site_value(section, field, value)
    return value[-1]['name']


@app.route('/admin/add-competition', methods=['POST'])
@role_required('editor')
def admin_add_competition():
    """The older form posting (comp_* names). The Events tab now posts to admin_add_event."""
    try:
        event = _add_event(request.form, request.form.get('comp_kind') or events.DEFAULT_KIND, prefix='comp')
        flash(_event_added(event), 'success')
    except UserFacingError as e:
        flash(str(e), 'error')
    except Exception:
        logger.exception('Error adding competition')
        flash('Error adding competition. The details were logged for the site maintainer.', 'error')
    return _admin_redirect('events')


@app.route('/admin/delete-competition/<comp_id>', methods=['POST'])
@role_required('editor')
def admin_delete_competition(comp_id):
    competition = _find_by_id('competitions', comp_id)
    if not competition:
        flash('That event no longer exists.', 'error')
        return _admin_redirect('events')
    db['competitions'].delete_one({'_id': competition['_id']})
    # A bake sale's own sign-up sheet goes with it.
    db['signup_sheets'].delete_one({'event_id': str(competition['_id'])})
    flash(f'Removed {competition.get("name") or "the event"}.', 'success')
    log_activity('competition_delete', f'Deleted competition: {competition.get("name", "Unknown")}',
                 details={'name': competition.get('name', 'Unknown'),
                          'location': competition.get('location', 'Unknown')})
    return _admin_redirect('events')


def _clamp_percent(value):
    try:
        return max(0, min(100, int(value)))
    except (TypeError, ValueError):
        return 0


def _team_blob_urls(team):
    """Every Vercel Blob URL a team document points at."""
    urls = [team.get('hero_image'), team.get('stl_path')]
    urls += [m.get('photo') for m in team.get('members', [])]
    return [u for u in urls if isinstance(u, str) and u.startswith('http')]


def _blob_still_used(url):
    """True when a team document (another season, say) or an account still shows this file."""
    return bool(db['teams'].find_one({'$or': [{'hero_image': url}, {'stl_path': url}, {'members.photo': url}]},
                                     {'_id': 1})
                or db['users'].find_one({'$or': [{'photo': url}, {'roster_card.photo': url},
                                                 {'profile.photos.path': url}]}, {'_id': 1}))


def _delete_blobs(urls, why):
    for url in urls:
        if _blob_still_used(url):
            continue
        try:
            delete_from_vercel_blob(url)
        except Exception:
            logger.exception('Failed to delete blob %s for %s', url, why)


def _park_roster_card(member, keep_photo=True):
    """Keep a linked member's card on their account, so putting them back restores it."""
    uid = str(member.get('user_id') or '')
    if ObjectId.is_valid(uid):
        card = dict(member) if keep_photo else dict(member, photo='')
        db['users'].update_one({'_id': ObjectId(uid)}, {'$set': {'roster_card': card}})


@app.route('/admin/delete-team/<id>', methods=['POST'])
@role_required('admin')
def admin_delete_team(id):
    team = _find_team(id)
    if not team:
        flash('That team no longer exists.', 'error')
        return _admin_redirect('teams')
    number = team.get('team_number', 'Unknown')
    db['teams'].delete_one({'_id': team['_id']})
    # Award counters are keyed by team number and shared by every season of it.
    other_season = db['teams'].find_one({'team_number': number}, {'_id': 1})
    if not other_season:
        db['awards'].delete_many({'team_number': number})
    for member in team.get('members', []):
        _park_roster_card(member, keep_photo=False)
    _delete_blobs(_team_blob_urls(team), 'a deleted team')
    refresh_auto_stats()
    label = _team_label(team)
    flash(f'Removed {label}.' + (' Its award counts were kept for the other season.' if other_season else ''),
          'success')
    log_activity('team_delete', f'Deleted team {label}: {team.get("nickname", "")}',
                 details={'team_number': number, 'nickname': team.get('nickname', ''),
                          'members_count': len(team.get('members', []))})
    return _admin_redirect('teams')


@app.route('/admin/create-user', methods=['POST'])
@role_required('admin')
def admin_create_user():
    form = request.form
    username = form.get('username', '').strip()
    email = form.get('email', '').strip().lower()
    password = form.get('password', '')
    role = form.get('role', 'member')
    full_name = collapse_whitespace(form.get('full_name', ''))
    error = ('Pick a valid role.' if role not in USER_ROLES else
             f'Names must be {FULL_NAME_MAX} characters or fewer.' if len(full_name) > FULL_NAME_MAX else
             _validate_account(username, email, password, form.get('confirm_password'), require_email=False))
    if error:
        flash(error, 'error')
        return _admin_redirect('users')
    user = {'username': username, 'email': email, 'role': role, 'status': 'active', 'created_at': _utcnow(),
            'password': bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt())}
    if full_name:
        user['full_name'] = full_name
    db['users'].insert_one(user)
    flash(f'Account "{username}" created. Put them on a team from the roster board.', 'success')
    log_activity('user_add', f'Created new user: {username}', details={'username': username, 'role': role})
    return _admin_redirect('users')


def _other_admin_exists(user_id):
    """Another admin who can actually sign in (a pending request does not count)."""
    return db['users'].count_documents({'role': 'admin', '_id': {'$ne': user_id},
                                        'status': {'$nin': ['pending']}}, limit=1) > 0


@app.route('/admin/update-user/<id>', methods=['POST'])
@role_required('admin')
def admin_update_user(id):
    user = _find_by_id('users', id)
    if not user:
        flash('That account no longer exists.', 'error')
        return _admin_redirect('users')
    form = request.form
    username = form.get('username', '').strip()
    email = form.get('email', '').strip().lower()
    password = form.get('password', '')
    role = form.get('role', 'member')
    full_name = collapse_whitespace(form.get('full_name', ''))
    error = ('Pick a valid role.' if role not in USER_ROLES else
             f'Names must be {FULL_NAME_MAX} characters or fewer.' if len(full_name) > FULL_NAME_MAX else
             _validate_account(username, email, password, form.get('confirm_password') if password else None,
                               existing=user, require_password=False))
    if not error and user.get('role') == 'admin' and role != 'admin' and not _other_admin_exists(user['_id']):
        error = 'Cannot remove the last admin.'
    if error:
        flash(error, 'error')
        return _admin_redirect('users')

    updates = {'username': username, 'email': email, 'role': role, 'full_name': full_name}
    changes = [f for f in updates if (user.get(f) or '') != updates[f]]
    if password:
        updates['password'] = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt())
        changes.append('password')
    # Any change that could let an existing session act as someone else
    # (or with a role/password it shouldn't have) invalidates that session.
    security_relevant = any(c in ('username', 'role', 'password') for c in changes)
    update_ops = {'$set': updates}
    if security_relevant:
        update_ops['$inc'] = {'session_version': 1}
    db['users'].update_one({'_id': user['_id']}, update_ops)
    if 'full_name' in changes or ('username' in changes and not full_name):
        _sync_profile(dict(user, username=username), full_name=full_name)

    # Keep the current session in sync when admins edit themselves
    if session.get('user') == user['username']:
        session['user'] = username
        session['role'] = role
        if security_relevant:
            session['session_version'] = user.get('session_version', 0) + 1

    flash(f'Saved {username}.' if changes else 'Nothing changed.', 'success')
    if changes:
        log_activity('user_update', f'Updated user: {username}',
                     details={'username': username, 'role': role, 'changes': changes})
    if session.get('role') != 'admin':
        return redirect(url_for('index'))
    return _admin_redirect('users')


@app.route('/admin/delete-user/<id>', methods=['POST'])
@role_required('admin')
def admin_delete_user(id):
    user = _find_by_id('users', id)
    if not user:
        flash('That account no longer exists.', 'error')
    elif user['username'] == session.get('user'):
        flash('You cannot delete your own account.', 'error')
    elif user.get('role') == 'admin' and not _other_admin_exists(user['_id']):
        flash('Cannot delete the last admin.', 'error')
    else:
        db['users'].delete_one({'_id': user['_id']})
        # Keep their roster card (it is still a real person), just without the login.
        for team in db['teams'].find({'members.user_id': id}):
            members = [dict(mem, user_id='') if mem.get('user_id') == id else mem
                       for mem in team['members']]
            db['teams'].update_one({'_id': team['_id']}, {'$set': {'members': members}})
        flash(f'Account "{user["username"]}" deleted. Their roster card stays, without a login.', 'success')
        log_activity('user_delete', f'Deleted user: {user["username"]}',
                     details={'username': user['username'], 'role': user.get('role', 'member')})
    return _admin_redirect('users')


@app.route('/admin/generate-reset-link/<id>', methods=['POST'])
@role_required('admin')
def admin_generate_reset_link(id):
    user = _find_by_id('users', id)
    if not user:
        flash('That account no longer exists.', 'error')
        return _admin_redirect('users')
    session['_generated_reset_link'] = _issue_reset_link(user)
    session['_generated_reset_link_user'] = user['username']
    flash(f'Reset link generated for {user["username"]}. Copy it below.', 'success')
    log_activity('reset_link_generate', f'Generated reset link for {user["username"]}',
                 details={'username': user['username']})
    return _admin_redirect('users')


MESSAGE_STATUSES = {'read': 'read', 'archive': 'archived', 'new': 'new'}


def _apply_message_action(message, action):
    """Mark read/unread, archive or delete one contact message. Returns the new status or 'deleted'."""
    if action == 'delete':
        db['contact_messages'].delete_one({'_id': message['_id']})
        # Log the sender only - never the message body.
        log_activity('message_delete', f'Deleted message from {message.get("email", "unknown")}',
                     details={'message_id': str(message['_id'])})
        return 'deleted'
    status = MESSAGE_STATUSES[action]
    db['contact_messages'].update_one({'_id': message['_id']}, {'$set': {'status': status}})
    log_activity(f'message_{action}', f'Message from {message.get("email", "unknown")} marked {status}',
                 details={'message_id': str(message['_id'])})
    return status


@app.route('/admin/messages/<id>/<action>', methods=['POST'])
@role_required('admin')
def admin_message_action(id, action):
    """Mark a contact message read, archive it, or delete it (no-JavaScript fallback)."""
    if action not in MESSAGE_STATUSES and action != 'delete':
        flash('Unknown message action.', 'error')
        return _admin_redirect('messages')
    message = _find_by_id('contact_messages', id)
    if not message:
        flash('Message not found.', 'error')
    else:
        result = _apply_message_action(message, action)
        flash('Message deleted.' if result == 'deleted' else f'Message marked {result}.', 'success')
    return _admin_redirect('messages')


# Partner is for groups that help without a sponsorship (a club, a school, a youth charity);
# it sorts after the paid levels.
SPONSOR_TIERS = ('Platinum', 'Gold', 'Silver', 'Bronze', 'Partner')
SPONSOR_NAME_MAX = 100


def sponsor_sort_key(sponsor):
    level = sponsor.get('level')
    rank = SPONSOR_TIERS.index(level) if level in SPONSOR_TIERS else len(SPONSOR_TIERS)
    return (rank, (sponsor.get('name') or '').lower())


@app.route('/admin/save-sponsor', methods=['POST'])
@role_required('admin')
def admin_save_sponsor():
    form = request.form
    sponsor_id = form.get('sponsor_id', '').strip()
    previous = None
    try:
        if sponsor_id:
            previous = _find_by_id('sponsors', sponsor_id)
            if not previous:
                raise UserFacingError('That sponsor no longer exists. Reload the page and try again.')
        name = _clean_text(form.get('name'), SPONSOR_NAME_MAX, 'Sponsor name', required=True)
        website = _clean_url(form.get('website'), 'Website')
        level = form.get('level', 'Bronze')
        if level not in SPONSOR_TIERS:
            raise UserFacingError('Pick a sponsorship level.')
        data = {'name': name, 'website': website, 'level': level}
        logo = request.files.get('logo')
        if logo and logo.filename:
            data['logo'] = checked_upload(logo, 'sponsors', allowed=IMAGE_EXTENSIONS, stem=name)
    except UserFacingError as e:
        flash(str(e), 'error')
        return _admin_redirect('sponsors')
    except Exception:
        logger.exception('Error saving sponsor')
        flash('Error saving sponsor. The details were logged for the site maintainer.', 'error')
        return _admin_redirect('sponsors')

    old_logo = (previous or {}).get('logo')
    remove_logo = form.get('remove_logo') == '1' and 'logo' not in data
    if previous:
        update = {'$set': data}
        if remove_logo:
            update['$unset'] = {'logo': ''}
        db['sponsors'].update_one({'_id': previous['_id']}, update)
        flash(f'Sponsor "{name}" updated.', 'success')
        log_activity('sponsor_update', f'Updated sponsor: {name}', details={'name': name, 'level': level})
    else:
        db['sponsors'].insert_one(data)
        flash(f'Sponsor "{name}" added.', 'success')
        log_activity('sponsor_add', f'Added new sponsor: {name}', details={'name': name, 'level': level})
    if isinstance(old_logo, str) and old_logo.startswith('http') and ('logo' in data or remove_logo):
        try:
            delete_from_vercel_blob(old_logo)
        except Exception:
            logger.exception('Error deleting old sponsor logo')
    return _admin_redirect('sponsors')


@app.route('/admin/delete-sponsor/<id>', methods=['POST'])
@role_required('admin')
def admin_delete_sponsor(id):
    sponsor = _find_by_id('sponsors', id)
    if not sponsor:
        flash('That sponsor no longer exists.', 'error')
        return _admin_redirect('sponsors')
    db['sponsors'].delete_one({'_id': sponsor['_id']})
    logo = sponsor.get('logo')
    if isinstance(logo, str) and logo.startswith('http'):
        try:
            delete_from_vercel_blob(logo)
        except Exception:
            logger.exception('Failed to delete logo blob %s for deleted sponsor', logo)
    flash(f'Removed {sponsor.get("name") or "the sponsor"}.', 'success')
    log_activity('sponsor_delete', f'Deleted sponsor: {sponsor.get("name", "Unknown")}',
                 details={'name': sponsor.get('name', 'Unknown'), 'level': sponsor.get('level', 'Unknown')})
    return _admin_redirect('sponsors')


@app.route('/admin/api/sponsor/<id>/logo', methods=['POST'])
@role_required('admin')
def admin_api_sponsor_logo(id):
    """Replace one sponsor's logo: a file dropped or pasted on its row in the list."""
    sponsor = _find_by_id('sponsors', id)
    if not sponsor:
        return _json_error('That sponsor no longer exists. Reload the page and try again.', 404)
    logo = request.files.get('logo')
    if not logo or not logo.filename:
        return _json_error('Choose a logo to upload.')
    name = sponsor.get('name') or 'sponsor'
    try:
        url = checked_upload(logo, 'sponsors', allowed=IMAGE_EXTENSIONS, stem=name)
    except UserFacingError as e:
        return _json_error(str(e))
    except Exception:
        logger.exception('Sponsor logo upload failed')
        return _json_error('Upload failed. Try again in a moment.', 502)
    db['sponsors'].update_one({'_id': sponsor['_id']}, {'$set': {'logo': url}})
    old = sponsor.get('logo')
    if isinstance(old, str) and old.startswith('http') and old != url:
        try:
            delete_from_vercel_blob(old)
        except Exception:
            logger.exception('Error deleting old sponsor logo')
    log_activity('sponsor_update', f'Updated logo for sponsor: {name}', details={'name': name, 'level': sponsor.get('level')})
    return jsonify({'ok': True, 'url': get_image_url(url)})

# --- People, roster board, inline admin edits, and the shared team editor ---
# Everything here speaks JSON to static/js/admin.js and static/js/team-editor.js.
# The CSRF hook covers these routes like any other POST; the browser sends the
# token in the X-CSRF-Token header.

def subteam_names():
    """The sub-teams a member can be on: the sub-team cards on the About page.

    One list for the whole site, so adding, renaming or removing a card in Site
    settings changes the team editor, the rosters and the About page together.
    """
    return [title for title in ((card.get('title') or '').strip() for card in site().about.subteams) if title]


def _listed_subteam(value):
    """`value` spelled as its About card spells it, or None when no card has that name."""
    return next((name for name in subteam_names() if name.lower() == value.lower()), None)


def _rename_subteams(old_cards, new_cards):
    """Carry a renamed sub-team card over to everyone on it.

    A card counts as renamed when the list keeps its length and the title in that
    spot is new while the old title is gone, so reordering cards changes nobody.
    """
    def titles(cards):
        return [(c.get('title') or '').strip() for c in cards or [] if isinstance(c, dict)]

    old, new = titles(old_cards), titles(new_cards)
    if len(old) != len(new):
        return
    old_set, new_set = {t.lower() for t in old}, {t.lower() for t in new}
    renames = {a.lower(): b for a, b in zip(old, new)
               if a and b and a.lower() not in new_set and b.lower() not in old_set}
    if not renames:
        return
    for team in db['teams'].find({'members.subteam': {'$exists': True}}, {'members': 1}):
        members = team.get('members') or []
        changed = False
        for m in members:
            target = renames.get((m.get('subteam') or '').strip().lower())
            if target:
                m['subteam'], changed = target, True
        if changed:
            db['teams'].update_one({'_id': team['_id']}, {'$set': {'members': members}})


DIVISIONS = ('High School', 'Middle School')
# Offered as <datalist> suggestions; people can still type anything.
ROLE_SUGGESTIONS = ('Captain', 'Co-Captain', 'Driver', 'Builder', 'Programmer', 'Designer (CAD)',
                    'Notebooker', 'Scout', 'Strategist', 'Outreach', 'Mentor')
GOAL_SUGGESTIONS = ('Qualify for States', 'Qualify for Worlds', 'Win a tournament', 'Win the Excellence Award',
                    'Win the Design Award', 'Top 10 in skills', 'Finish the notebook every week',
                    'Reliable autonomous')
SPEC_SUGGESTIONS = {
    'drive_train': ('6-motor 450 RPM', '6-motor 600 RPM', '8-motor 450 RPM', '4-motor 200 RPM',
                    'X-drive', 'Mecanum'),
    'lift_system': ('4-bar lift', '6-bar lift', 'Double reverse 4-bar', 'Cascade lift', 'Arm', 'None'),
    'intake': ('Side rollers', 'Front rollers', 'Claw', 'Conveyor', 'Flex-wheel intake'),
    'auton_consistency': ('50%', '60%', '70%', '80%', '90%', '95%', '100%'),
}
FIRST_CLUB_YEAR = 2005


def current_season(today=None):
    """VEX seasons run spring to spring; the new game is revealed at Worlds in late April."""
    today = today or _utcnow()
    start = today.year if today.month >= 5 else today.year - 1
    return f'{start}-{(start + 1) % 100:02d}'


def season_options(existing=()):
    """Next season, this one and the eight before it, plus any odd value already stored."""
    start = int(current_season()[:4]) + 1
    seasons = [f'{y}-{(y + 1) % 100:02d}' for y in range(start, start - 10, -1)]
    return seasons + sorted({s for s in existing if s and s not in seasons}, reverse=True)


def year_options():
    return list(range(_utcnow().year + 1, FIRST_CLUB_YEAR - 1, -1))


def month_suggestions():
    """'Mon YYYY' for the last two years and the next one, newest first, for journey dates."""
    now = _utcnow()
    months = []
    for offset in range(12, -25, -1):
        index = now.year * 12 + now.month - 1 + offset
        months.append(datetime.date(index // 12, index % 12 + 1, 1).strftime('%b %Y'))
    return months
# Anyone can reach these, so no SVG (it can carry script).
MEMBER_UPLOAD_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
LIST_MAX_ITEMS = 30
GOAL_NOTE_MAX = 200
GOAL_OWNERS_MAX = 8


def _json_body():
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def _json_error(message, status=400):
    return jsonify({'error': message}), status


def _new_member_id():
    return secrets.token_hex(8)


def _ensure_member_ids():
    """Give every roster entry a stable member_id so a drag can name one exact person."""
    for team in db['teams'].find({'members': {'$elemMatch': {'member_id': {'$exists': False}}}}):
        members = [m if m.get('member_id') else dict(m, member_id=_new_member_id())
                   for m in team.get('members', [])]
        db['teams'].update_one({'_id': team['_id']}, {'$set': {'members': members}})


def _team_label(team):
    label = (team.get('title') if is_group(team) else None) or team.get('team_number') or 'Team'
    if team.get('season'):
        label += f" ({team['season']})"
    return label


def _card(member):
    """The fields the board and editor need, with the user id as a plain string."""
    return {
        'member_id': member.get('member_id', ''),
        'name': member.get('name') or '',
        'role': member.get('role') or '',
        'user_id': str(member.get('user_id') or ''),
        'photo': real_photo(member.get('photo') or ''),
        'subteam': member.get('subteam') or '',
    }


def _clean_text(value, limit, field_label, required=False):
    text = value.strip() if isinstance(value, str) else ('' if value is None else str(value).strip())
    if required and not text:
        raise UserFacingError(f'{field_label} cannot be empty.')
    if len(text) > limit:
        raise UserFacingError(f'{field_label} must be {limit} characters or fewer.')
    return text


def _clean_year(value, field_label):
    text = str(value if value is not None else '').strip()
    if not text:
        return None
    try:
        year = int(text)
    except ValueError:
        raise UserFacingError(f'{field_label} must be a number.') from None
    if not 0 <= year <= 2100:
        raise UserFacingError(f'{field_label} is out of range.')
    return year


def _clean_url(value, field_label):
    text = _clean_text(value, 500, field_label)
    if text and not re.match(r'https?://', text, re.IGNORECASE):
        raise UserFacingError(f'{field_label} must start with http:// or https://.')
    return text


def _same_season(team):
    """Query for team documents in the same season as `team` (a missing season matches missing)."""
    return {'season': team.get('season') or {'$in': [None, '']}}


def _rosters_to_leave(user_id, team):
    """Rosters an account must leave to join `team`: every robot team that season, or just that group.

    A person is on at most one robot team per season but can sit in any number of
    groups (Media, Fundraising, ...), with or without a robot team. Earlier seasons
    keep their login, so a move from one team to another reads as a transfer.
    """
    if is_group(team):
        return {'_id': team['_id'], 'members.user_id': user_id}
    return {'members.user_id': user_id, **ROBOT_TEAMS, **_same_season(team)}


def _current_team_ids():
    """_ids of each team's newest season: the rosters the board, nav and editors work with."""
    return [t['_id'] for t in _newest_season_docs().values()]


def _pull_user_from_rosters(user_id, team):
    db['teams'].update_many(_rosters_to_leave(user_id, team), {'$pull': {'members': {'user_id': user_id}}})


def _on_any_roster(user_id):
    return db['teams'].find_one({'members.user_id': user_id, '_id': {'$in': _current_team_ids()}},
                                {'_id': 1}) is not None


# --- Profile sync ---
# The account holds a person's name and photo. Every roster card linked to it
# (each team and group, every season) and the card parked on the account keep a
# copy, so team pages still render from one document.

def _display_name(user):
    return user.get('full_name') or user.get('username', '')


def _sync_profile(user, full_name=None, photo=None, delete_old=True):
    """Set the account's name and/or photo and copy them onto every linked roster card.

    Pass only what changed. full_name '' clears the account's name (cards then
    show the username); photo '' clears the photo. Photos nothing shows any
    more are deleted from storage.
    """
    uid = str(user['_id'])
    sets, unsets, card = {}, {}, {}
    if full_name is not None:
        (sets if full_name else unsets)['full_name'] = full_name
        card['name'] = full_name or user.get('username', '')
    if photo is not None:
        (sets if photo else unsets)['photo'] = photo
        card['photo'] = photo
    if not card:
        return
    old = {user.get('photo')} if photo is not None else set()
    parked = user.get('roster_card')
    if isinstance(parked, dict):
        old.add(parked.get('photo') if photo is not None else None)
        sets['roster_card'] = dict(parked, **card)
    update = {}
    if sets:
        update['$set'] = sets
    if unsets:
        update['$unset'] = unsets
    db['users'].update_one({'_id': user['_id']}, update)
    _ensure_member_ids()
    for team in db['teams'].find({'members.user_id': uid}, {'members': 1}):
        for m in team.get('members') or []:
            if str(m.get('user_id') or '') != uid:
                continue
            if photo is not None:
                old.add(m.get('photo'))
            # One card at a time by its id, so an edit to anyone else's card in between is kept.
            db['teams'].update_one({'_id': team['_id'], 'members.member_id': m.get('member_id')},
                                   {'$set': {f'members.$.{k}': v for k, v in card.items()}})
    if delete_old:
        _delete_blobs([u for u in old if isinstance(u, str) and u.startswith('http') and u != photo],
                      'a replaced profile photo')


def _adopt_card(user, card, delete_old=True):
    """After a card is linked to an account, make them agree.

    The account wins where it has a name or photo; where it has none, it takes
    the card's (an admin often names and photographs a roster card first).
    """
    user = db['users'].find_one({'_id': user['_id']}) or user
    name = user.get('full_name') or (card.get('name') if card.get('name') != user.get('username') else '')
    _sync_profile(user, full_name=name or '', photo=user.get('photo') or card.get('photo') or '',
                  delete_old=delete_old)


# Accounts and cards saved before names and photos were kept in step get one catch-up.
# v2 runs it again for cards that still showed an older photo than the account.
PROFILE_SYNC_MARK = 'profile_sync_v2'
_profiles_reconciled = False


def _reconcile_profiles():
    """Bring every linked account and its cards into step, once per database.

    Same rule as linking a card: the account's name and photo win, and an account
    without one takes it from its newest season's card. Nothing is deleted from
    storage here, since older seasons may have shown a different photo on purpose.
    """
    global _profiles_reconciled
    if _profiles_reconciled:
        return
    _profiles_reconciled = True
    try:
        if not db['site_metadata'].find_one({'_id': SEASON_LOGINS_MARK}, {'_id': 1}):
            _relink_past_seasons()
        if not db['site_metadata'].find_one({'_id': PROFILE_SYNC_MARK}, {'_id': 1}):
            _catch_up_profiles()
    except Exception:
        # A catch-up must never take a page down; it runs again after the next restart.
        logger.exception('Profile catch-up failed')


SEASON_LOGINS_MARK = 'season_logins_v1'


def _relink_past_seasons():
    """Give earlier seasons' cards back the logins "New season" used to strip from them.

    A card is linked only when its name matches exactly one account (by the account's
    name or a card it is linked to), and never onto a second robot team that season.
    """
    _ensure_member_ids()
    names = {}

    def add(name, uid):
        key = collapse_whitespace(name or '').lower()
        if key and uid:
            names.setdefault(key, set()).add(uid)

    for user in db['users'].find({'status': {'$ne': 'pending'}}, {'full_name': 1}):
        add(user.get('full_name'), str(user['_id']))
    teams = list(db['teams'].find({}, {'members': 1, 'season': 1, 'kind': 1, 'team_number': 1}))
    for team in teams:
        for m in team.get('members') or []:
            add(m.get('name'), str(m.get('user_id') or ''))
    taken = {}  # season -> logins already on a robot team that season
    for team in teams:
        if not is_group(team):
            taken.setdefault(team.get('season') or '', set()).update(
                str(m['user_id']) for m in team.get('members') or [] if m.get('user_id'))
    current = set(_current_team_ids())
    for team in teams:
        if team['_id'] in current:
            continue
        on_card = {str(m.get('user_id')) for m in team.get('members') or [] if m.get('user_id')}
        season_taken = set() if is_group(team) else taken.setdefault(team.get('season') or '', set())
        for m in team.get('members') or []:
            match = names.get(collapse_whitespace(m.get('name') or '').lower(), set())
            if m.get('user_id') or not m.get('member_id') or len(match) != 1:
                continue
            uid = next(iter(match))
            if uid in on_card or uid in season_taken:
                continue
            db['teams'].update_one({'_id': team['_id'], 'members.member_id': m['member_id']},
                                   {'$set': {'members.$.user_id': uid}})
            on_card.add(uid)
            season_taken.add(uid)
    db['site_metadata'].update_one({'_id': SEASON_LOGINS_MARK}, {'$set': {'at': _utcnow()}}, upsert=True)


def _catch_up_profiles():
    newest = {}
    for team in db['teams'].find({'members.user_id': {'$nin': ['', None]}}, {'members': 1, 'season': 1}):
        for m in team.get('members') or []:
            uid = str(m.get('user_id') or '')
            if ObjectId.is_valid(uid) and (team.get('season') or '') >= newest.get(uid, ('', None))[0]:
                newest[uid] = (team.get('season') or '', m)
    for uid, (_, card) in newest.items():
        user = db['users'].find_one({'_id': ObjectId(uid)})
        if user:
            _adopt_card(user, card, delete_old=False)
    db['site_metadata'].update_one({'_id': PROFILE_SYNC_MARK}, {'$set': {'at': _utcnow()}}, upsert=True)


def _linked_account(member):
    uid = str(member.get('user_id') or '')
    return db['users'].find_one({'_id': ObjectId(uid)}) if ObjectId.is_valid(uid) else None


def _card_for_user(user):
    """The roster entry an account gets when placed on a team.

    Taking someone off every roster parks their card on the account, so
    putting them back (or Undo) restores their name, role and photo instead of
    starting over from the username.
    """
    parked = user.get('roster_card')
    if isinstance(parked, dict) and parked.get('member_id'):
        return dict(parked, user_id=str(user['_id']))
    return {'member_id': _new_member_id(), 'name': _display_name(user),
            'role': 'Member', 'user_id': str(user['_id']), 'photo': user.get('photo') or ''}


def _place_user_on_team(user, team):
    """Add an account to a roster (taking it off any other robot team). Returns the new card."""
    _pull_user_from_rosters(str(user['_id']), team)
    member = _card_for_user(user)
    db['teams'].update_one({'_id': team['_id']}, {'$push': {'members': member}})
    db['users'].update_one({'_id': user['_id']}, {'$unset': {'roster_card': ''}})
    _adopt_card(user, member)
    team = db['teams'].find_one({'_id': team['_id']}, {'members': 1})
    return next((m for m in team.get('members', []) if m.get('member_id') == member['member_id']), member)


# --- Approvals and roles ---

def _is_active(user):
    # Accounts made before sign-up existed have no status and count as active.
    return user.get('status', 'active') == 'active'


def _unlinked_card_team(member_id):
    """The team holding this roster card, if the card has no login linked to it yet."""
    return db['teams'].find_one({'members': {'$elemMatch': {'member_id': member_id,
                                                            'user_id': {'$in': ['', None]}}}})


def _link_card(team, member_id, user):
    """Attach a login to a roster card that had none. The account leaves any other robot team."""
    uid = str(user['_id'])
    _pull_user_from_rosters(uid, team)
    db['teams'].update_one({'_id': team['_id'], 'members.member_id': member_id},
                           {'$set': {'members.$.user_id': uid}})
    db['users'].update_one({'_id': user['_id']}, {'$unset': {'roster_card': ''}})
    team = db['teams'].find_one({'_id': team['_id']})
    _adopt_card(user, next(m for m in team.get('members', []) if m.get('member_id') == member_id))
    team = db['teams'].find_one({'_id': team['_id']})
    return next(m for m in team.get('members', []) if m.get('member_id') == member_id)


@app.route('/admin/api/users/<id>/approve', methods=['POST'])
@role_required('admin')
def admin_api_approve_user(id):
    body = _json_body()
    role = body.get('role', 'member')
    if role not in USER_ROLES:
        return _json_error('Pick a valid role.')
    user = _find_by_id('users', id)
    if not user:
        return _json_error('That account no longer exists.', 404)
    if user.get('status') != 'pending':
        return _json_error('That request was already handled.', 409)
    team, claim = None, str(body.get('member_id') or '')
    if claim:
        team = _unlinked_card_team(claim)
        if not team:
            return _json_error('That roster card is already linked to a login, or was removed.', 409)
    elif body.get('team_id'):
        team = _find_team(body['team_id'])
        if not team:
            return _json_error('That team no longer exists.', 404)

    db['users'].update_one({'_id': user['_id']},
                           {'$set': {'status': 'active', 'role': role},
                            '$unset': {'requested_team': ''}})
    card = None
    if claim:
        card = _card(_link_card(team, claim, user))
    elif team:
        card = _card(_place_user_on_team(user, team))
    refresh_auto_stats()
    log_activity('user_approve', f"Approved {user['username']} as {role}"
                 + (f" on {_team_label(team)}" if team else ''),
                 details={'username': user['username'], 'role': role})
    return jsonify({'ok': True, 'member': card, 'team_id': str(team['_id']) if team else None,
                    'user': {'_id': id, 'username': user['username'], 'role': role}})


@app.route('/admin/api/users/<id>/reject', methods=['POST'])
@role_required('admin')
def admin_api_reject_user(id):
    user = _find_by_id('users', id)
    if not user:
        return _json_error('That account no longer exists.', 404)
    if user.get('status') != 'pending':
        return _json_error('Only pending requests can be rejected.', 409)
    db['users'].delete_one({'_id': user['_id']})
    log_activity('user_reject', f"Rejected account request from {user['username']}",
                 details={'username': user['username']})
    return jsonify({'ok': True})


@app.route('/admin/api/users/<id>/role', methods=['POST'])
@role_required('admin')
def admin_api_user_role(id):
    role = _json_body().get('role')
    if role not in USER_ROLES:
        return _json_error('Pick a valid role.')
    user = _find_by_id('users', id)
    if not user:
        return _json_error('User not found.', 404)
    if not _is_active(user):
        return _json_error('Approve this account first.', 409)
    if user.get('role') == role:
        return jsonify({'ok': True})
    if user.get('role') == 'admin' and not _other_admin_exists(user['_id']):
        return _json_error('Cannot remove the last admin.')
    db['users'].update_one({'_id': user['_id']},
                           {'$set': {'role': role}, '$inc': {'session_version': 1}})
    if session.get('user') == user['username']:
        session['role'] = role
        session['session_version'] = user.get('session_version', 0) + 1
    log_activity('user_update', f"Changed {user['username']} to {role}",
                 details={'username': user['username'], 'role': role, 'changes': ['role']})
    return jsonify({'ok': True, 'self_demoted': session.get('user') == user['username'] and role != 'admin'})


@app.route('/admin/api/users/<id>/photo', methods=['POST'])
@role_required('admin')
def admin_api_user_photo(id):
    """A photo dropped on someone's People board card: their profile photo, on their
    account, member page and every roster card, the same as setting it from /account."""
    user = _find_by_id('users', id)
    if not user:
        return _json_error('That account no longer exists.', 404)
    file = request.files.get('photo')
    if not file or not file.filename:
        return _json_error('Choose a photo to upload.')
    try:
        url = checked_upload(file, 'users', user['username'], allowed=MEMBER_UPLOAD_EXTENSIONS, stem='photo')
    except UserFacingError as e:
        return _json_error(str(e))
    except Exception:
        logger.exception('Admin profile photo upload failed')
        return _json_error('Upload failed. Try again in a moment.', 502)
    _sync_profile(user, photo=url)
    log_activity('user_update', f"Changed the photo for {user['username']}",
                 details={'username': user['username'], 'changes': ['photo']})
    return jsonify({'ok': True, 'url': get_image_url(url)})


# --- Roster board ---

@app.route('/admin/api/roster/move', methods=['POST'])
@role_required('admin')
def admin_api_roster_move():
    """Put a roster card (or a not-yet-rostered account) on a team or group, or take it off.

    Each person is on at most one robot team, so dropping on a team moves them
    there, keeping their groups. Dropping on a group adds them to it and leaves
    them where they were. `to_team_id` null takes the card off its roster (a card
    with no login only with `remove`, which Undo uses). `mode` in the response is
    "move" when a card changed rosters and "add" when a new card joined one while
    the dragged card stayed put; `from_team_id` is where the card came from, for Undo.
    """
    body = _json_body()
    member_id, user_id, to_id = body.get('member_id'), body.get('user_id'), body.get('to_team_id')
    _ensure_member_ids()

    target = None
    if to_id:
        target = _find_team(to_id)
        if not target:
            return _json_error('That team no longer exists.', 404)

    user = None
    if member_id:
        source = db['teams'].find_one({'members.member_id': member_id})
        if not source:
            return _json_error('That person is no longer on a roster.', 404)
        member = next(m for m in source['members'] if m.get('member_id') == member_id)
    elif user_id:
        user = _find_by_id('users', user_id)
        if not user:
            return _json_error('User not found.', 404)
        if not _is_active(user):
            return _json_error('Approve this account before putting it on a team.', 409)
        source = db['teams'].find_one({'members.user_id': str(user['_id']), **ROBOT_TEAMS,
                                       '_id': {'$in': _current_team_ids()}})
        member = (next(m for m in source['members'] if m.get('user_id') == str(user['_id'])) if source
                  else _card_for_user(user))
    else:
        return _json_error('Say who to move.')

    linked = str(member.get('user_id') or '')
    name = member.get('name') or 'That person'
    if not target and not linked and not body.get('remove'):
        # Unassigned lists accounts; a card with no login would simply vanish.
        return _json_error('People without a login are removed in the team editor.')
    if target and source and source['_id'] == target['_id']:
        return jsonify({'ok': True, 'mode': 'move', 'member': _card(member), 'from_team_id': str(source['_id']),
                        'to_team_id': str(source['_id'])})

    # A group card dropped on a team stays in its group. If the person already
    # has a team card, that card moves; otherwise they get a new one.
    added = bool(target) and (is_group(target) or (source is not None and is_group(source)))
    if target and not is_group(target) and source and is_group(source):
        robot = (db['teams'].find_one({'members.user_id': linked, **ROBOT_TEAMS, **_same_season(target)})
                 if linked else None)
        if robot and robot['_id'] == target['_id']:
            return _json_error(f'{name} is already on {_team_label(target)}.', 409)
        if robot:
            source, added = robot, False
            member = next(m for m in robot['members'] if m.get('user_id') == linked)
        else:
            account = _find_by_id('users', linked) if linked else None
            source, member = None, (_card_for_user(account) if account else _copied_card(member))
    elif target and is_group(target):
        if linked and db['teams'].find_one({'_id': target['_id'], 'members.user_id': linked}, {'_id': 1}):
            return _json_error(f'{name} is already in {_team_label(target)}.', 409)
        member = _copied_card(member)
    elif target and source and (source.get('season') or '') != (target.get('season') or ''):
        # An earlier season's roster is history: moving on to another season's team
        # leaves that card in place, so the person's career shows both teams.
        added, member = True, _copied_card(member)

    from_id = str(source['_id']) if source else None
    if source and not added:
        db['teams'].update_one({'_id': source['_id']},
                               {'$pull': {'members': {'member_id': member['member_id']}}})
    if target:
        if linked:
            _pull_user_from_rosters(linked, target)
        db['teams'].update_one({'_id': target['_id']}, {'$push': {'members': member}})
    if linked and ObjectId.is_valid(linked):
        if target and not is_group(target):
            db['users'].update_one({'_id': ObjectId(linked)}, {'$unset': {'roster_card': ''}})
        elif not target and source and not is_group(source):
            db['users'].update_one({'_id': ObjectId(linked)}, {'$set': {'roster_card': member}})
    refresh_auto_stats()

    who = member.get('name') or 'a member'
    if not target:
        what = f"Took {who} off {_team_label(source) if source else 'every roster'}"
    else:
        what = f"{'Added' if added else 'Moved'} {who} to {_team_label(target)}"
    log_activity('roster_move', what,
                 details={'name': member.get('name'), 'from': from_id,
                          'to': str(target['_id']) if target else None})
    return jsonify({'ok': True, 'mode': 'add' if added else 'move', 'member': _card(member),
                    'from_team_id': from_id, 'to_team_id': str(target['_id']) if target else None,
                    'unassigned': bool(linked) and not target and not _on_any_roster(linked)})


def _copied_card(member):
    """A new roster card for the same person: name, photo and login, but a fresh id and role."""
    return {'member_id': _new_member_id(), 'name': member.get('name') or '', 'role': 'Member',
            'user_id': str(member.get('user_id') or ''), 'photo': member.get('photo') or ''}


@app.route('/admin/api/roster/link', methods=['POST'])
@role_required('admin')
def admin_api_roster_link():
    """Give a roster card with no login an account, or (user_id null) take the login off a card."""
    body = _json_body()
    member_id = str(body.get('member_id') or '')
    team = db['teams'].find_one({'members.member_id': member_id}) if member_id else None
    if not team:
        return _json_error('That person is no longer on a roster.', 404)
    member = next(m for m in team['members'] if m.get('member_id') == member_id)
    if body.get('user_id') is None:
        linked = str(member.get('user_id') or '')
        if not linked:
            return jsonify({'ok': True, 'member': _card(member)})
        db['teams'].update_one({'_id': team['_id'], 'members.member_id': member_id},
                               {'$set': {'members.$.user_id': ''}})
        log_activity('roster_link', f"Unlinked the login from {member.get('name')}'s card on {_team_label(team)}",
                     details={'member_id': member_id})
        return jsonify({'ok': True, 'member': _card(dict(member, user_id=''))})

    user = _find_by_id('users', body.get('user_id'))
    if not user:
        return _json_error('User not found.', 404)
    if not _is_active(user):
        return _json_error('Approve this account first.', 409)
    if member.get('user_id'):
        return _json_error('That card already has a login. Unlink it first.', 409)
    card = _link_card(team, member_id, user)
    refresh_auto_stats()
    log_activity('roster_link', f"Linked {user['username']} to {member.get('name')} on {_team_label(team)}",
                 details={'member_id': member_id, 'username': user['username']})
    return jsonify({'ok': True, 'member': _card(card), 'team_id': str(team['_id'])})


# --- Club numbers, awards, events ---

def _clean_count(value, limit, label='That number'):
    """A whole number from 0 to limit. JSON floats like 3.0 pass; booleans, 3.9 and Infinity do not."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    elif isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int):
        raise UserFacingError('Enter a whole number.')
    if value < 0:
        raise UserFacingError(f'{label} cannot be negative.')
    if value > limit:
        raise UserFacingError(f'{label} can be at most {limit:,}.')
    return value


@app.route('/admin/api/stats', methods=['POST'])
@role_required('admin')
def admin_api_stats():
    body = _json_body()
    field = body.get('field')
    if field not in STAT_FIELDS:
        return _json_error('Unknown statistic.')
    label = STAT_LABELS[field]
    if 'mode' in body:
        mode = body.get('mode')
        if field not in AUTO_STAT_FIELDS or mode not in ('auto', 'manual'):
            return _json_error('That number cannot count itself.')
        refresh_auto_stats()
        db['site_metadata'].update_one({'_id': 'global_stats'}, {'$set': {f'modes.{field}': mode}}, upsert=True)
        shown = public_stats(db['site_metadata'].find_one({'_id': 'global_stats'}))[field]
        log_activity('stats_update', f'{label} is now {"counted automatically" if mode == "auto" else "typed in"}',
                     details={'field': field, 'mode': mode})
        return jsonify({'ok': True, 'mode': mode, 'value': shown})
    try:
        value = _clean_count(body.get('value'), STAT_LIMITS[field], label)
    except UserFacingError as e:
        return _json_error(str(e))
    prev = (db['site_metadata'].find_one({'_id': 'global_stats'}) or {}).get(field, 0)
    db['site_metadata'].update_one({'_id': 'global_stats'}, {'$set': {field: value}}, upsert=True)
    change_key = field.replace('_count', '').replace('_built', '') + '_change'
    log_activity('stats_update', f'Set {label.lower()} to {value}', details={field: value, change_key: value - prev})
    return jsonify({'ok': True, 'value': value})


AWARD_COUNT_MAX = 999
AWARD_TITLE_MAX = 80
# The award artwork in static/assets/icons (the other files there are site icons).
AWARD_ICONS = ('exellence_award.png', 'tournament_champions.png', 'tournament_finalists.png',
               'design_award.png', 'judges_award.png', 'innovate_award.png', 'create_award.png',
               'amaze_award.png', 'robot_skills_champion.png', 'sportsmanship.png', 'triple_crown.png',
               'world_championship.png')
AWARD_BORDERS = ('gold', 'purple', 'red', 'green', 'blue', 'yellow', 'grey')


def award_icon_label(filename):
    return filename.rsplit('.', 1)[0].replace('exellence', 'excellence').replace('_', ' ').title()


def _ensure_award_order():
    """Give every club award category a sort position, and every team copy its category's."""
    link_team_award_categories()
    unsorted = list(db['awards'].find({'team_number': {'$exists': False}, 'sort': {'$exists': False}},
                                      {'_id': 1}).sort('_id', 1))
    if unsorted:
        top = max([a.get('sort') or 0 for a in db['awards'].find({'team_number': {'$exists': False},
                                                                  'sort': {'$exists': True}}, {'sort': 1})],
                  default=0)
        for offset, award in enumerate(unsorted, 1):
            db['awards'].update_one({'_id': award['_id']}, {'$set': {'sort': top + offset}})
    for category in db['awards'].find({'team_number': {'$exists': False}}, {'sort': 1}):
        db['awards'].update_many({'category_id': str(category['_id']), 'sort': {'$ne': category.get('sort')}},
                                 {'$set': {'sort': category.get('sort')}})


def _award_category_fields(body, partial=False):
    """Validated style fields for an award category, from a JSON body."""
    out = {}
    if 'title' in body or not partial:
        out['title'] = _clean_text(body.get('title'), AWARD_TITLE_MAX, 'Award name', required=True)
    if 'icon' in body or not partial:
        if body.get('icon') not in AWARD_ICONS:
            raise UserFacingError('Pick an icon for the award.')
        out['icon'] = body['icon']
    if 'border' in body:
        if body['border'] not in ('',) + AWARD_BORDERS:
            raise UserFacingError('Pick a listed border colour.')
        out['border'] = body['border'] or None
    if 'layout' in body:
        if body['layout'] not in ('', 'wide'):
            raise UserFacingError('Pick a listed layout.')
        out['layout'] = body['layout'] or None
    if 'shimmer' in body:
        out['shimmer'] = bool(body['shimmer'])
    return out


def _category_title_taken(title, exclude=None):
    query = {'team_number': {'$exists': False}, 'title': re.compile(f'^{re.escape(title)}$', re.IGNORECASE)}
    if exclude is not None:
        query['_id'] = {'$ne': exclude}
    return bool(db['awards'].find_one(query, {'_id': 1}))


@app.route('/admin/api/award-categories', methods=['POST'])
@role_required('admin')
def admin_api_award_category_add():
    try:
        fields = _award_category_fields(_json_body())
    except UserFacingError as e:
        return _json_error(str(e))
    if _category_title_taken(fields['title']):
        return _json_error(f'There is already an award called "{fields["title"]}".', 409)
    _ensure_award_order()
    top = max([a.get('sort') or 0 for a in db['awards'].find({'team_number': {'$exists': False}}, {'sort': 1})],
              default=0)
    category = dict(fields, count=0, sort=top + 1)
    category['_id'] = db['awards'].insert_one(category).inserted_id
    numbers = sorted({n for n in db['teams'].distinct('team_number', ROBOT_TEAMS) if n})
    if numbers:
        db['awards'].insert_many([_award_copy(category, n) for n in numbers])
    log_activity('award_category_add', f'Added award category "{fields["title"]}"',
                 details={'title': fields['title']})
    flash(f'Added "{fields["title"]}" to the club and to every team.', 'success')
    return jsonify({'ok': True, 'id': str(category['_id'])})


@app.route('/admin/api/award-categories/<id>', methods=['POST', 'DELETE'])
@role_required('admin')
def admin_api_award_category(id):
    category = _find_by_id('awards', id)
    if not category or 'team_number' in category:
        return _json_error('That award category no longer exists.', 404)
    link_team_award_categories()
    if request.method == 'DELETE':
        db['awards'].delete_many({'category_id': str(category['_id'])})
        db['awards'].delete_one({'_id': category['_id']})
        refresh_auto_stats()
        log_activity('award_category_delete', f'Deleted award category "{category.get("title")}"',
                     details={'title': category.get('title')})
        flash(f'Deleted "{category.get("title")}" and every team\'s count of it.', 'success')
        return jsonify({'ok': True})
    try:
        fields = _award_category_fields(_json_body(), partial=True)
    except UserFacingError as e:
        return _json_error(str(e))
    if not fields:
        return _json_error('Nothing to change.')
    if 'title' in fields and _category_title_taken(fields['title'], exclude=category['_id']):
        return _json_error(f'There is already an award called "{fields["title"]}".', 409)
    db['awards'].update_one({'_id': category['_id']}, {'$set': fields})
    db['awards'].update_many({'category_id': str(category['_id'])}, {'$set': fields})
    log_activity('award_category_update', f'Changed award category "{category.get("title")}"',
                 details={'title': category.get('title'), 'fields': sorted(fields)})
    return jsonify({'ok': True, **{k: v for k, v in fields.items()}})


@app.route('/admin/api/award-categories/<id>/move', methods=['POST'])
@role_required('admin')
def admin_api_award_category_move(id):
    step = _json_body().get('step')
    if step not in (-1, 1):
        return _json_error('Move up or down one place.')
    _ensure_award_order()
    ordered = list(db['awards'].find({'team_number': {'$exists': False}}).sort(AWARD_ORDER))
    index = next((i for i, a in enumerate(ordered) if str(a['_id']) == id), None)
    if index is None:
        return _json_error('That award category no longer exists.', 404)
    other = index + step
    if not 0 <= other < len(ordered):
        return jsonify({'ok': True})
    a, b = ordered[index], ordered[other]
    for doc, sort in ((a, b.get('sort')), (b, a.get('sort'))):
        db['awards'].update_one({'_id': doc['_id']}, {'$set': {'sort': sort}})
        db['awards'].update_many({'category_id': str(doc['_id'])}, {'$set': {'sort': sort}})
    return jsonify({'ok': True})


@app.route('/admin/api/awards/<id>', methods=['POST'])
@role_required('admin')
def admin_api_award(id):
    try:
        count = _clean_count(_json_body().get('count'), AWARD_COUNT_MAX, 'Counts')
    except UserFacingError as e:
        return _json_error(str(e))
    award = _find_by_id('awards', id)
    if not award:
        return _json_error('Award not found.', 404)
    change = count - award.get('count', 0)
    db['awards'].update_one({'_id': award['_id']}, {'$set': {'count': count}})
    if change:
        owner = f"Team {award['team_number']} " if award.get('team_number') else ''
        log_activity('awards_update', f'{owner}"{award.get("title", "Award")}" set to {count}',
                     details={'title': award.get('title'), 'team_number': award.get('team_number'),
                              'count_change': change})
        if not award.get('team_number'):
            refresh_auto_stats()
    return jsonify({'ok': True, 'count': count})


EVENT_FIELDS = ('name', 'kind', 'location', 'date', 'link', 'details', 'fundraiser')


@app.route('/admin/api/events/<id>', methods=['POST'])
@role_required('editor')
def admin_api_event(id):
    body = _json_body()
    field = body.get('field')
    event = _find_by_id('competitions', id)
    if not event:
        return _json_error('Event not found.', 404)
    if field not in EVENT_FIELDS:
        return _json_error('That field cannot be edited here.')
    try:
        if field == 'name':
            value = _clean_text(body.get('value'), EVENT_TEXT_MAX, 'Event name', required=True)
        elif field == 'location':
            value = _clean_text(body.get('value'), EVENT_TEXT_MAX, 'Location')
        elif field == 'link':
            value = _clean_url(body.get('value'), 'Event link')
        elif field == 'kind':
            value = _event_kind(body.get('value'))
        elif field == 'details':
            value = _clean_text(body.get('value'), events.DETAILS_MAX, 'Details')
        elif field == 'fundraiser':
            value = _bake_sale_fundraiser(body.get('value'))
        else:
            value = parse_event_date(body.get('value'))
    except UserFacingError as e:
        return _json_error(str(e))
    old = event.get(field)
    db['competitions'].update_one({'_id': event['_id']}, {'$set': {field: value}})
    if field not in ('link', 'fundraiser'):
        _sync_bake_sale_sheets()
    log_activity('competition_update', f'Updated {field} of {event.get("name", "an event")}',
                 details={'name': event.get('name'), 'field': field,
                          'from': _loggable(old), 'to': _loggable(value)})
    return jsonify({'ok': True})


@app.route('/admin/api/events/prune', methods=['POST'])
@role_required('editor')
def admin_api_events_prune():
    """Delete every event whose start time has passed."""
    result = db['competitions'].delete_many({'date': {'$lt': club_now()}})
    if result.deleted_count:
        log_activity('competition_delete', f'Cleared {result.deleted_count} past event'
                     f'{"s" if result.deleted_count != 1 else ""}', details={'count': result.deleted_count})
    return jsonify({'ok': True, 'deleted': result.deleted_count})


# --- Admin Events tab: bake sale and volunteer sheets ---
# The same signup_sheets rows the Member Hub shows and members sign up on. Roles and
# who is on them are managed in the hub; here editors add a sheet, change its title,
# date, place and details, or delete it.

SHEET_FIELDS = ('title', 'date', 'location', 'details')


@app.route('/admin/add-sheet', methods=['POST'])
@role_required('editor')
def admin_add_sheet():
    user = _session_user()
    _label, roles = sheets.SHEET_KINDS.get(request.form.get('sheet_kind'), sheets.SHEET_KINDS['bake_sale'])
    fields, error = sheets.clean_sheet({
        'title': request.form.get('sheet_title'), 'date': request.form.get('sheet_date'),
        'location': request.form.get('sheet_location'), 'details': request.form.get('sheet_details'),
        'roles': [dict(r) for r in roles]})
    if error:
        flash(error, 'error')
        return _admin_redirect('events')
    db['signup_sheets'].insert_one(dict(fields, signups={}, created_by=user['username'], created_at=_utcnow()))
    log_activity('signup_sheet', f"{user['username']} made the sign-up sheet {fields['title']}", user=user['username'])
    flash(f"Added {fields['title']}. Members can sign up for it in {site().resources['hero_title']}.", 'success')
    return _admin_redirect('events')


@app.route('/admin/api/sheets/<sheet_id>', methods=['POST'])
@role_required('editor')
def admin_api_sheet(sheet_id):
    """Save one field of a sheet. Its roles and everyone on them stay as they are."""
    user = _session_user()
    body = _json_body()
    field = body.get('field')
    sheet = _find_by_id('signup_sheets', sheet_id)
    if not sheet:
        return _json_error('That sheet is gone.', 404)
    if field not in SHEET_FIELDS:
        return _json_error('That field cannot be edited here.')
    current = {'title': sheet['title'], 'date': sheet['date'].strftime('%Y-%m-%dT%H:%M'),
               'location': sheet.get('location') or '', 'details': sheet.get('details') or '',
               'roles': sheet.get('roles') or []}
    fields, error = sheets.clean_sheet(dict(current, **{field: body.get('value')}), sheet.get('roles') or ())
    if error:
        return _json_error(error)
    db['signup_sheets'].update_one({'_id': sheet['_id']}, {'$set': {field: fields[field]}})
    log_activity('signup_sheet', f"{user['username']} edited the sign-up sheet {fields['title']}",
                 user=user['username'])
    return jsonify({'ok': True})


@app.route('/admin/delete-sheet/<sheet_id>', methods=['POST'])
@role_required('editor')
def admin_delete_sheet(sheet_id):
    user = _session_user()
    sheet = _find_by_id('signup_sheets', sheet_id)
    if not sheet:
        flash('That sheet is gone.', 'error')
        return _admin_redirect('events')
    db['signup_sheets'].delete_one({'_id': sheet['_id']})
    _dismiss_bake_sale_sheet(sheet)
    log_activity('signup_sheet', f"{user['username']} deleted the sign-up sheet {sheet['title']}", user=user['username'])
    flash(f"Removed {sheet['title']}.", 'success')
    return _admin_redirect('events')


def _loggable(value, limit=200):
    """A short, JSON-safe copy of a value for the activity log."""
    if isinstance(value, datetime.datetime):
        return value.strftime('%Y-%m-%d %H:%M')
    if isinstance(value, list):
        value = ', '.join(str(v) for v in value)
    text = '' if value is None else str(value)
    return text if len(text) <= limit else text[:limit - 1] + '…'


# --- Teams and seasons ---

TEAM_NUMBER_RE = re.compile(r'[A-Z0-9-]{1,20}')
GROUP_SLUG_RE = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
GROUP_SLUG_MAX, GROUP_TITLE_MAX = 40, 60
SEASON_RE = re.compile(r'\d{4}-\d{2}')


@app.route('/admin/quick-team', methods=['POST'])
@role_required('admin')
def admin_quick_team():
    """Create a team from just its number and go straight to the editor."""
    number = request.form.get('team_number', '').strip().upper()
    if not TEAM_NUMBER_RE.fullmatch(number):
        flash('Enter a team number like 77628D.', 'error')
        return _admin_redirect('teams')
    if db['teams'].find_one({'team_number': number}):
        flash(f'Team {number} already exists. To start its next season, use "New season" on its card.', 'error')
        return _admin_redirect('teams')
    team_id = db['teams'].insert_one({'team_number': number, 'season': current_season(), 'nickname': '',
                                      'tagline': '', 'specs': {}, 'members': [], 'goals': [],
                                      'journey': []}).inserted_id
    seed_team_awards(number)
    refresh_auto_stats()
    log_activity('team_add', f'Added new team {number}', details={'team_number': number, 'members_count': 0})
    flash(f'Team {number} created. Fill in the details below; everything saves as you go.', 'success')
    return redirect(url_for('manage_team', team_id=str(team_id)))


def group_slug(title):
    """The URL slug for a group title: "Media & Outreach" becomes media-outreach."""
    return re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:GROUP_SLUG_MAX].strip('-')


@app.route('/admin/quick-group', methods=['POST'])
@role_required('admin')
def admin_quick_group():
    """Create a group (Media, Fundraising, ...) from just its title and go to its editor."""
    title = collapse_whitespace(request.form.get('title', ''))
    slug = group_slug(title)
    if not slug or len(title) > GROUP_TITLE_MAX:
        flash(f'Give the group a name of up to {GROUP_TITLE_MAX} characters, like Media.', 'error')
        return _admin_redirect('teams')
    clash = db['teams'].find_one({'team_number': {'$in': [slug, slug.upper()]}}, {'kind': 1, 'title': 1})
    if clash:
        flash(f'{_team_label(clash)} already uses that name.', 'error')
        return _admin_redirect('teams')
    team_id = db['teams'].insert_one({'kind': GROUP_KIND, 'team_number': slug, 'title': title,
                                      'season': current_season(), 'tagline': '', 'members': [], 'goals': [],
                                      'journey': []}).inserted_id
    refresh_auto_stats()
    log_activity('team_add', f'Added new group {title}', details={'team_number': slug, 'members_count': 0})
    flash(f'{title} created. Fill in the details below; everything saves as you go.', 'success')
    return redirect(url_for('manage_team', team_id=str(team_id)))


CARRIED_TEAM_FIELDS = ('kind', 'title', 'team_number', 'nickname', 'tagline', 'division', 'since', 'worlds_appearances',
                       'robotevents_number', 'notebook_link', 'hero_image', 'hide_cad')


@app.route('/admin/api/teams/<id>/new-season', methods=['POST'])
@role_required('admin')
def admin_api_new_season(id):
    """Start a team's next season: same identity and roster, fresh specs, goals and journey.

    Last season keeps its roster with logins, so each person's career shows every
    season. Someone already on another robot team for the new season has
    transferred, so they are left off the new roster.
    """
    team = _find_team(id)
    if not team:
        return _json_error('That team no longer exists.', 404)
    season = str(_json_body().get('season') or '').strip()
    if not SEASON_RE.fullmatch(season):
        return _json_error('Pick a season like 2026-27.')
    number = team.get('team_number')
    if db['teams'].find_one({'team_number': number, 'season': season}, {'_id': 1}):
        return _json_error(f'{number} already has a {season} profile.', 409)
    members = team.get('members') or []
    if not is_group(team):
        moved = {str(m.get('user_id')) for t in db['teams'].find({'season': season, **ROBOT_TEAMS}, {'members': 1})
                 for m in t.get('members') or [] if m.get('user_id')}
        members = [m for m in members if str(m.get('user_id') or '') not in moved]
    doc = {k: team[k] for k in CARRIED_TEAM_FIELDS if team.get(k) not in (None, '')}
    doc.update(season=season, specs={}, goals=[], journey=[],
               members=[dict(m, member_id=_new_member_id()) for m in members])
    try:
        new_id = db['teams'].insert_one(doc).inserted_id
    except DuplicateKeyError:
        return _json_error(f'{number} already has a {season} profile.', 409)
    if not is_group(team):
        seed_team_awards(number)
    refresh_auto_stats()
    log_activity('season_add', f'Started {season} for {number}', details={'team_number': number, 'season': season})
    flash(f'{number} {season} is ready. Last season stays on the team page under its season picker.', 'success')
    return jsonify({'ok': True, 'url': url_for('manage_team', team_id=str(new_id))})


# --- Contact messages, newsletter, activity ---

@app.route('/admin/api/messages/<id>', methods=['POST'])
@role_required('admin')
def admin_api_message(id):
    action = _json_body().get('action')
    if action not in MESSAGE_STATUSES and action != 'delete':
        return _json_error('Unknown message action.')
    message = _find_by_id('contact_messages', id)
    if not message:
        return _json_error('That message no longer exists.', 404)
    return jsonify({'ok': True, 'status': _apply_message_action(message, action)})


@app.route('/admin/api/messages/bulk', methods=['POST'])
@role_required('admin')
def admin_api_messages_bulk():
    body = _json_body()
    action, ids = body.get('action'), body.get('ids')
    if action not in MESSAGE_STATUSES and action != 'delete':
        return _json_error('Unknown message action.')
    if not isinstance(ids, list) or not ids or len(ids) > 500:
        return _json_error('Pick up to 500 messages.')
    object_ids = [ObjectId(i) for i in ids if isinstance(i, str) and ObjectId.is_valid(i)]
    query = {'_id': {'$in': object_ids}}
    if action == 'delete':
        done = db['contact_messages'].delete_many(query).deleted_count
    else:
        done = db['contact_messages'].update_many(query, {'$set': {'status': MESSAGE_STATUSES[action]}}).matched_count
    if done:
        verb = 'Deleted' if action == 'delete' else f'Marked {MESSAGE_STATUSES[action]}'
        log_activity('message_delete' if action == 'delete' else f'message_{action}',
                     f'{verb} {done} message{"s" if done != 1 else ""}', details={'count': done})
    return jsonify({'ok': True, 'count': done, 'status': 'deleted' if action == 'delete' else MESSAGE_STATUSES[action]})


@app.route('/admin/api/subscribers/<id>', methods=['DELETE'])
@role_required('admin')
def admin_api_subscriber_delete(id):
    subscriber = _find_by_id('newsletter_subscribers', id)
    if not subscriber:
        return _json_error('That address is no longer on the list.', 404)
    db['newsletter_subscribers'].delete_one({'_id': subscriber['_id']})
    log_activity('subscriber_remove', f'Removed {subscriber.get("email")} from the newsletter',
                 details={'email': subscriber.get('email')})
    return jsonify({'ok': True})


ACTIVITY_PAGE = 30


def _activity_row(a):
    stamp = a.get('timestamp')
    return {'_id': str(a['_id']), 'type': a.get('type'), 'icon': get_activity_icon(a.get('type')),
            'title': get_activity_title(a.get('type')), 'description': a.get('description') or '',
            'user': a.get('user') or '', 'ago': get_time_ago(stamp) if stamp else '',
            'when': stamp.strftime('%b %d, %Y %I:%M %p UTC') if stamp else '',
            'timestamp': stamp.isoformat() if stamp else ''}


def activity_page(group='', before=None, limit=None):
    """Newest activity first; `before` (an ISO timestamp) continues an earlier page."""
    limit = limit or ACTIVITY_PAGE
    query = {}
    if group:
        query['type'] = {'$in': activity_types_in(group)}
    if before:
        query['timestamp'] = {'$lt': before}
    rows = [_activity_row(a) for a in db['activities'].find(query).sort('timestamp', -1).limit(limit + 1)]
    return rows[:limit], len(rows) > limit


@app.route('/admin/api/activity')
@role_required('admin')
def admin_api_activity():
    group = request.args.get('group', '')
    if group and group not in dict(ACTIVITY_GROUPS):
        return _json_error('Unknown filter.')
    before = None
    if request.args.get('before'):
        try:
            before = datetime.datetime.fromisoformat(request.args['before'])
        except ValueError:
            return _json_error('Bad page marker.')
    rows, more = activity_page(group, before)
    return jsonify({'items': rows, 'more': more})


# --- Site content editor ---

def _blob_srcs(value):
    """Uploaded image URLs anywhere inside a stored site-content value."""
    if isinstance(value, dict):
        found = [value['src']] if isinstance(value.get('src'), str) else []
        return found + [s for v in value.values() if isinstance(v, (dict, list)) for s in _blob_srcs(v)]
    if isinstance(value, list):
        return [s for v in value for s in _blob_srcs(v)]
    return []


def _preview_url(page):
    """Where the settings editor's preview shows a page: the page itself, asking to be framed."""
    endpoint = page.preview
    if endpoint == 'team':
        teams = sorted((t for t in _newest_season_docs().values() if not is_group(t) and t.get('team_number')),
                       key=team_sort_key)
        return url_for('team_page', team_number=teams[0]['team_number'], preview=1) if teams else None
    return url_for(endpoint, preview=1) if endpoint else None


@app.route('/admin/site')
@role_required('admin')
def admin_site():
    context = _site_editor_context(site_content.SECTIONS)
    overrides = context['overrides']
    changed = {key for section, fields in overrides.items() for key in (f'{section}.{f}' for f in fields or {})}
    return render_template('page_editor.html', active_page='admin', **context,
                           pages=site_content.GROUPED_PAGES, page_groups=site_content.PAGE_GROUPS,
                           page_map=site_content.PAGE_MAP, common_jobs=site_content.COMMON_JOBS,
                           page_changes={p.key: len(changed & set(p.keys())) for p in site_content.PAGES},
                           preview_urls={p.key: _preview_url(p) for p in site_content.PAGES},
                           gallery_keys=sorted(k for k in image_manifest if k.startswith('photos/carousel')),
                           group_choices=_group_choices(), can_pick_group=True, moved_keys=FUNDRAISER_LIST_KEYS)


# --- Admin search --------------------------------------------------------------------
# The site search box (Ctrl+K, static/js/script.js) also finds, for admins, every dashboard
# tab, every site setting, and the club's people, teams, events and sponsors. It is fetched
# when the box opens, so ordinary pages do not carry it.

# (tab, title, what is there, extra words to match)
ADMIN_SEARCH_TABS = (
    ('overview', 'Overview', 'What needs attention, homepage numbers and quick actions', 'dashboard command center'),
    ('users', 'People', 'Approve sign-ups, move people between teams, accounts and roles',
     'users accounts members roles roster approve password reset link login'),
    ('teams', 'Teams', 'Teams and groups, new seasons and team page editors', 'groups season roster robot'),
    ('events', 'Events', 'Events, bake sales, sign-up sheets and fundraisers',
     'calendar competitions countdown volunteering sheets'),
    ('awards', 'Awards', 'Club award totals and each team\'s counts', 'trophies categories achievements'),
    ('sponsors', 'Sponsors', 'Sponsors and their logos on the Donate page', 'donors tiers logos'),
    ('messages', 'Messages', 'Contact form messages and newsletter subscribers', 'inbox contact newsletter subscribers csv'),
    ('site', 'Site', 'Every section of the site editor', 'settings content pages text'),
    ('activity', 'Activity', 'Who changed what, and when', 'log history audit changes'),
)
# (title, where it goes, what it does, extra words). A string goes to that dashboard anchor;
# a tuple is (endpoint, anchor).
ADMIN_SEARCH_ACTIONS = (
    ('Add an event', 'events?add', 'Put a competition, outreach day or meeting on the calendar', 'new create schedule competition'),
    ('Add a team', 'teams?add', 'Start a new robot team or group', 'new create group'),
    ('Add a sponsor', 'sponsors?add', 'List a sponsor on the Donate page', 'new create donor'),
    ('Add an account', 'users?add', 'Make a login for someone by hand', 'new create user member login'),
    ('Approve sign-ups', 'users', 'See who is waiting for an account', 'pending approval new members'),
    ('Change the homepage numbers', 'overview?at=homepage-numbers', 'Teams, members, awards and hours on the homepage',
     'stats counts auto typed'),
    ('Post an announcement', ('admin_site', 'announcement'), 'A strip across the top of every page', 'banner notice alert'),
    ('Put the site under construction', ('admin_site', 'construction'), 'Hide the whole site or single pages',
     'maintenance hide offline'),
    ('Export the newsletter list', ('admin_subscribers_csv', None), 'Download every subscriber as a CSV', 'download emails'),
)
SEARCH_VALUE_MAX = 2000


def _search_words(value):
    """The words a setting currently shows, so search finds a setting by the text on the page."""
    out = []

    def walk(v, key=''):
        if isinstance(v, str):
            if key != 'src':
                out.append(v)
        elif isinstance(v, dict):
            for k, item in v.items():
                walk(item, k)
        elif isinstance(v, (list, tuple)):
            for item in v:
                walk(item)

    walk(value)
    return ' '.join(' '.join(out).split())[:SEARCH_VALUE_MAX]


def _anchor_word(text):
    return urllib.parse.quote(text or '', safe='')


def admin_search_items():
    items = []

    def add(kind, title, url, desc, keywords=''):
        items.append({'kind': kind, 'title': title, 'url': url, 'desc': desc, 'keywords': keywords, 'members': True})

    for title, where, desc, words in ADMIN_SEARCH_ACTIONS:
        url = url_for('admin_dashboard', _anchor=where) if isinstance(where, str) else url_for(where[0], _anchor=where[1])
        add('Action', title, url, desc, words)
    for tab, title, desc, words in ADMIN_SEARCH_TABS:
        add('Admin', f'{title} tab', url_for('admin_dashboard', _anchor=tab), desc, words)

    values = site_content.merged(_site_view_overrides())
    for page in site_content.GROUPED_PAGES:
        add('Settings', page.title, url_for('admin_site', _anchor=page.key), f'Site settings · {page.blurb}')
    for section in site_content.SECTIONS:
        for field in section.fields:
            key = f'{section.key}.{field.key}'
            page = site_content.PAGE_MAP[site_content.PAGE_OF[key]]
            where = ' › '.join(part for part in (page.title, field.group) if part)
            if key in FUNDRAISER_LIST_KEYS:
                url = url_for('admin_dashboard', _anchor='events?at=siteEditor')
            else:
                url = url_for('admin_site', _anchor=key)
            add('Setting', field.label, url, where + (f' · {field.hint}' if field.hint else ''),
                _search_words(values[section.key][field.key]))

    for u in db['users'].find({}, {'username': 1, 'full_name': 1, 'email': 1, 'role': 1, 'status': 1}).sort('username', 1):
        pending = u.get('status') == 'pending'
        add('Person', u.get('full_name') or u['username'],
            url_for('admin_dashboard', _anchor='users' if pending else 'users?find=' + _anchor_word(u['username'])),
            ('Waiting for approval' if pending else (u.get('role') or 'member').capitalize() + ' account') + f" · @{u['username']}",
            f"{u['username']} {u.get('email') or ''}")
    for t in sorted(_newest_season_docs().values(), key=team_sort_key):
        add('Team', f'Edit the {_team_label(t)} page', url_for('manage_team', team_id=str(t['_id'])),
            'Group page editor' if is_group(t) else 'Team page editor: roster, robot, goals and journey',
            f"{t.get('team_number') or ''} {t.get('nickname') or ''} {t.get('title') or ''}")
    today = datetime.datetime.combine(club_now().date(), datetime.time())
    for c in db['competitions'].find({'date': {'$gte': today}}).sort('date', 1).limit(50):
        add('Event', c.get('name') or 'Event', url_for('admin_dashboard', _anchor='events?find=' + _anchor_word(c.get('name'))),
            ' · '.join(part for part in (c['date'].strftime('%b %d, %Y'), c.get('location')) if part))
    for s in load_sponsors():
        add('Sponsor', s.get('name') or 'Sponsor', url_for('admin_dashboard', _anchor='sponsors?find=' + _anchor_word(s.get('name'))),
            f"{s['tier'].capitalize()} sponsor" if s.get('tier') else 'Sponsor')
    return items


@app.route('/admin/api/search-index')
@role_required('admin')
def admin_search_index():
    response = jsonify({'items': admin_search_items()})
    response.headers['Cache-Control'] = 'private, no-store'
    return response


def _site_editor_context(sections):
    """What both editors (/admin/site and /manage/fundraisers) need to draw their fields.
    In draft mode the fields show the draft, and drafted fields are marked."""
    overrides, draft = _site_overrides(), _site_draft()
    drafting = site_draft_mode()
    shown = _with_draft(overrides, draft) if drafting else overrides
    return dict(sections=sections, values=site_content.merged(shown), overrides=shown,
                draft_mode=drafting, drafted={key: set(fields or {}) for key, fields in draft.items()} if drafting else {},
                draft_count=sum(len(fields or {}) for fields in draft.values()),
                tokens=site_content.TOKENS, icons=site_content.ICONS, platforms=site_content.SOCIAL_PLATFORMS,
                day_names=site_content.DAY_NAMES, club_timezone=CLUB_TIMEZONE)


def _site_field(key):
    section, field = site_content.field_for(key)
    if not field:
        raise UserFacingError('That setting does not exist.')
    return section, field


class SiteAccessError(UserFacingError):
    status = 403


def _is_admin(user):
    return bool(user) and role_at_least(user.get('role', 'member'), 'admin')


def _check_site_access(section, field):
    """Admins edit everything. The fundraising group edits its own section, but only
    editors and admins choose which group that is."""
    user = _session_user()
    if _is_admin(user):
        return
    if section.role == 'fundraisers' and can_manage_fundraisers(user):
        if field.key == 'owner_group' and not role_at_least(user.get('role', 'member'), 'editor'):
            raise SiteAccessError('Only editors and admins can change the fundraising group.')
        return
    raise SiteAccessError('You do not have permission to do that.')


def _site_log_type(section):
    return 'fundraiser_edit' if section.key == 'fundraisers' else 'site_edit'


# Earlier values of each setting, newest first, so any change can be taken back.
SITE_HISTORY_KEEP = 15
# Newest first. Two saves can share a timestamp; the id breaks the tie in insert order.
SITE_HISTORY_ORDER = [('at', -1), ('_id', -1)]


def _record_site_change(section, field, old, value, verb='Changed'):
    """Log a published change and remember the value it replaced."""
    key = f'{section.key}.{field.key}'
    if key == 'about.subteams':
        _rename_subteams(old, value)
    if value == field.default and verb == 'Changed':
        verb = 'Reset'
    label = f'{verb} "{field.label}" on {section.title}' + (' to the original' if verb == 'Reset' else '')
    log_activity(_site_log_type(section), label,
                 details={'key': key, 'from': _loggable(old), 'to': _loggable(value)})
    history = db['site_history']
    history.insert_one({'key': key, 'value': old, 'at': _utcnow(), 'by': session.get('user')})
    extra = [doc['_id'] for doc in history.find({'key': key}, {'_id': 1}).sort(SITE_HISTORY_ORDER)
             .skip(SITE_HISTORY_KEEP)]
    if extra:
        history.delete_many({'_id': {'$in': extra}})


def _site_srcs_in_use():
    """Uploaded images that the published site or the draft still shows."""
    return set(_blob_srcs(_site_overrides())) | set(_blob_srcs(_site_draft()))


def _check_site_images(value, old):
    """Only images uploaded through the editor may be stored, so a setting can never
    point the public pages at some other website's picture."""
    new = set(_blob_srcs(value)) - set(_blob_srcs(old))
    if not new:
        return
    known = {doc['_id'] for doc in db['site_uploads'].find({'_id': {'$in': list(new)}}, {'_id': 1})}
    if new - known - _site_srcs_in_use():
        raise UserFacingError('That photo was not uploaded here, or has since been deleted. Upload it again.')


def _site_response(section, field, value):
    """The save answer, plus a warning when the section now does something unexpected."""
    shown = site_content.merged(_site_view_overrides())[section.key]
    warnings = site_content.warnings(section.key, shown, club_now())
    body = {'ok': True, 'value': value, 'custom': value != field.default}
    if site_draft_mode():
        draft = _site_draft()
        body.update(draft=True, drafted=field.key in (draft.get(section.key) or {}),
                    draft_count=sum(len(fields or {}) for fields in draft.values()))
    if warnings:
        body['warning'] = warnings[0]
    return jsonify(body)


def _store_site_value(section, field, value):
    """Save one value: into the draft while drafting, otherwise straight to the site."""
    key = f'{section.key}.{field.key}'
    stored = _site_overrides()
    published = (stored.get(section.key) or {}).get(field.key, field.default)
    stamp = {'updated_at': _utcnow(), 'updated_by': session.get('user')}
    if site_draft_mode():
        drafted = _site_draft().get(section.key) or {}
        old = drafted.get(field.key, published)
        _check_site_images(value, old)
        path = f'draft.{key}'
        # A draft that matches the live site is no change at all.
        update = {'$unset': {path: ''}, '$set': stamp} if value == published else {'$set': {path: value, **stamp}}
        db['site_metadata'].update_one({'_id': SITE_CONTENT_ID}, update, upsert=True)
        return
    _check_site_images(value, published)
    path = f'values.{key}'
    update = {'$unset': {path: ''}, '$set': stamp} if value == field.default else {'$set': {path: value, **stamp}}
    db['site_metadata'].update_one({'_id': SITE_CONTENT_ID}, update, upsert=True)
    _delete_site_blobs(set(_blob_srcs(published)) - set(_blob_srcs(value)))
    if published != value:
        _record_site_change(section, field, published, value)


@app.route('/admin/api/site', methods=['POST'])
@login_required
def admin_api_site():
    body = _json_body()
    key = str(body.get('key') or '')
    try:
        section, field = _site_field(key)
        _check_site_access(section, field)
        value = site_content.clean_value(field, body.get('value'))
        if key == 'fundraisers.owner_group' and value not in _group_slugs():
            raise UserFacingError('Pick one of the groups.')
        _store_site_value(section, field, value)
    except (UserFacingError, site_content.ContentError) as e:
        return _json_error(str(e), getattr(e, 'status', 400))
    return _site_response(section, field, value)


@app.route('/admin/api/site/reset', methods=['POST'])
@login_required
def admin_api_site_reset():
    key = str(_json_body().get('key') or '')
    try:
        section, field = _site_field(key)
        _check_site_access(section, field)
        _store_site_value(section, field, field.default)
    except UserFacingError as e:
        return _json_error(str(e), getattr(e, 'status', 400))
    return _site_response(section, field, field.default)


def _history_preview(value):
    """A one-line description of an earlier value."""
    if isinstance(value, bool):
        return 'On' if value else 'Off'
    if isinstance(value, dict):
        return 'A photo'
    if isinstance(value, list) and value and isinstance(value[0], dict):
        first = next((v for v in value[0].values() if isinstance(v, str) and v), '')
        return f'{len(value)} entr{"y" if len(value) == 1 else "ies"}' + (f', starting "{first[:60]}"' if first else '')
    return _loggable(value, 120) or '(empty)'


@app.route('/admin/api/site/history')
@login_required
def admin_api_site_history():
    """Earlier values of one setting, newest first, ready to put back with a normal save."""
    key = str(request.args.get('key') or '')
    try:
        section, field = _site_field(key)
        _check_site_access(section, field)
    except UserFacingError as e:
        return _json_error(str(e), getattr(e, 'status', 400))
    items = [{'value': doc['value'], 'at': doc['at'].strftime('%b %d, %Y %I:%M %p UTC'),
              'by': doc.get('by') or '', 'preview': _history_preview(doc['value']),
              'original': doc['value'] == field.default}
             for doc in db['site_history'].find({'key': key}).sort(SITE_HISTORY_ORDER).limit(SITE_HISTORY_KEEP)]
    return jsonify({'items': items})


@app.route('/admin/api/site/draft', methods=['POST'])
@role_required('admin')
def admin_api_site_draft():
    """Draft mode on or off, or publish or throw away what the draft holds."""
    action = _json_body().get('action')
    if action in ('on', 'off'):
        session['site_draft'] = action == 'on'
        return jsonify({'ok': True, 'draft_mode': action == 'on'})
    draft = _site_draft()
    overrides = _site_overrides()
    if action == 'discard':
        db['site_metadata'].update_one({'_id': SITE_CONTENT_ID}, {'$unset': {'draft': ''}})
        _delete_site_blobs(set(_blob_srcs(draft)) - set(_blob_srcs(overrides)))
        return jsonify({'ok': True})
    if action != 'publish':
        return _json_error('Unknown action.')
    sets, unsets, changed = {}, {}, []
    for section_key, fields in draft.items():
        for field_key, value in (fields or {}).items():
            section, field = site_content.field_for(f'{section_key}.{field_key}')
            if not field:
                continue
            old = (overrides.get(section_key) or {}).get(field_key, field.default)
            if old == value:
                continue
            path = f'values.{section_key}.{field_key}'
            if value == field.default:
                unsets[path] = ''
            else:
                sets[path] = value
            changed.append((section, field, old, value))
    update = {'$unset': {'draft': '', **unsets}, '$set': {**sets, 'updated_at': _utcnow(),
                                                          'updated_by': session.get('user')}}
    db['site_metadata'].update_one({'_id': SITE_CONTENT_ID}, update, upsert=True)
    for section, field, old, value in changed:
        _record_site_change(section, field, old, value)
    _delete_site_blobs(set(_blob_srcs(overrides)) - set(_blob_srcs(_site_overrides())))
    session['site_draft'] = False
    return jsonify({'ok': True, 'published': len(changed)})


def _delete_site_blobs(urls):
    """Delete uploaded site images that no setting (published or drafted) uses any more."""
    if not urls:
        return
    still_used = _site_srcs_in_use()
    for url in urls:
        if url in still_used or not url.startswith('https://'):
            continue
        try:
            delete_from_vercel_blob(url)
            db['site_uploads'].delete_one({'_id': url})
        except Exception:
            logger.exception('Could not delete site image %s', url)


# An upload no setting picked up within a day (the save failed, the tab closed, or
# another photo replaced it before saving) is deleted the next time anyone uploads.
SITE_UPLOAD_GRACE = datetime.timedelta(days=1)


def _sweep_site_uploads():
    cutoff = _utcnow() - SITE_UPLOAD_GRACE
    stale = [doc['_id'] for doc in db['site_uploads'].find({'at': {'$lt': cutoff}}, {'_id': 1}).limit(50)]
    if not stale:
        return
    in_use = _site_srcs_in_use()
    kept = [url for url in stale if url in in_use]
    if kept:
        # Still shown somewhere: look again tomorrow rather than every upload.
        db['site_uploads'].update_many({'_id': {'$in': kept}}, {'$set': {'at': _utcnow()}})
    _delete_site_blobs([url for url in stale if url not in in_use])


@app.route('/admin/api/site/image', methods=['POST'])
@login_required
def admin_api_site_image():
    """Store an image for a site setting. The browser sends its pixel size, since
    production has no image library to measure it."""
    user = _session_user()
    if not (_is_admin(user) or can_manage_fundraisers(user)):
        return _json_error('You do not have permission to do that.', 403)
    file = request.files.get('file')
    if not file or not file.filename:
        return _json_error('Choose an image to upload.')
    try:
        width = _clean_count(int(request.form.get('width', 0)), site_content.IMAGE_MAX_SIDE, 'Width')
        height = _clean_count(int(request.form.get('height', 0)), site_content.IMAGE_MAX_SIDE, 'Height')
        if not width or not height:
            raise UserFacingError('Could not read the image size. Try a JPEG or PNG.')
        url = checked_upload(file, 'site', allowed=MEMBER_UPLOAD_EXTENSIONS, stem='image')
    except ValueError as e:
        message = str(e) if isinstance(e, UserFacingError) else 'Could not read the image size.'
        return _json_error(message)
    except Exception:
        logger.exception('Site image upload failed')
        return _json_error('Upload failed. Try again in a moment.', 502)
    db['site_uploads'].insert_one({'_id': url, 'at': _utcnow(), 'by': session.get('user')})
    try:
        _sweep_site_uploads()
    except Exception:
        logger.exception('Could not sweep unused site images')
    return jsonify({'ok': True, 'image': {'src': url, 'width': width, 'height': height}})


def site_image_url(image):
    """URL for a stored site image: a built-in photo key or an uploaded file."""
    if not image:
        return ''
    if image.get('key') in image_manifest:
        return url_for('static', filename=image_manifest[image['key']]['src'])
    return site_content.css_url(image.get('src'))


app.jinja_env.globals['site_image_url'] = site_image_url


# --- Shared team editor ---

# field -> (label, max length) for text a team member may edit on their own team.
MEMBER_TEAM_FIELDS = {
    'nickname': ('Nickname', 80),
    'tagline': ('Tagline', 200),
    'notebook_link': ('Notebook link', 500),
    'specs.drive_train': ('Drive train', 120),
    'specs.lift_system': ('Lift system', 120),
    'specs.intake': ('Intake', 120),
    'specs.auton_consistency': ('Auton consistency', 40),
    'layout': ('Page layout', None),
}
# Editors and admins only. Blank values are removed rather than stored.
ADMIN_TEAM_FIELDS = {
    'team_number': ('Team number', 20),
    'season': ('Season', 20),
    'division': ('Division', 40),
    'robotevents_number': ('RobotEvents number', 20),
    'since': ('Competing since', None),
    'worlds_appearances': ('Worlds appearances', None),
    'hidden': ('Hidden from the site menu', None),
    'hide_cad': ('CAD model hidden', None),
    'title': ('Group name', GROUP_TITLE_MAX),
}
# Fields that only mean something for one kind of team.
ROBOT_ONLY_FIELDS = {'nickname', 'notebook_link', 'hide_cad', 'division', 'robotevents_number', 'worlds_appearances',
                     'specs.drive_train', 'specs.lift_system', 'specs.intake', 'specs.auton_consistency'}
GROUP_ONLY_FIELDS = {'title'}
MEMBER_CARD_FIELDS = {'name': ('Name', 100), 'role': ('Role', 100), 'roles': ('Roles', 200),
                      'subteam': ('Sub-team', 60), 'since': ('Member since', None)}


def _session_user():
    """The full user document for this request, looked up once."""
    if 'session_user' not in g:
        user = _current_db_user()
        g.session_user = db['users'].find_one({'_id': user['_id']}) if user else None
    return g.session_user


def _team_access(team, user):
    """(can_admin, own_member_id, is_member) for this user on this team."""
    can_admin = role_at_least(user.get('role', 'member'), 'editor')
    uid = str(user['_id'])
    own = next((m.get('member_id') for m in team.get('members', []) if str(m.get('user_id') or '') == uid), None)
    return can_admin, own, own is not None


def _load_team_for_edit(team_id):
    """(team, user, can_admin, own_member_id) or a JSON error response."""
    user = _session_user()
    if not user:
        session.clear()
        return None, _json_error('Please sign in again.', 401)
    team = _find_team(team_id)
    if not team:
        return None, _json_error('Team not found.', 404)
    can_admin, own, is_member = _team_access(team, user)
    if not (can_admin or is_member):
        return None, _json_error('You can only edit your own team.', 403)
    return (team, user, can_admin, own), None


def _team_edit_log(team, user, what, old=None, new=None):
    details = {'team_number': team.get('team_number'), 'what': what}
    if old is not None or new is not None:
        details.update({'from': _loggable(old), 'to': _loggable(new)})
    log_activity('team_edit', f"{user['username']} updated {what} on {_team_label(team)}",
                 user=user['username'], details=details)


def _own_rosters():
    """Current-season teams and groups the signed-in user is on: their team first, then groups."""
    if 'own_rosters' not in g:
        user = _current_db_user()
        uid = str(user['_id']) if user else ''
        g.own_rosters = sorted((t for t in _newest_season_docs().values()
                                if any(str(m.get('user_id') or '') == uid for m in t.get('members') or [])),
                               key=team_sort_key) if user else []
    return g.own_rosters


def my_team_url():
    """Link to the signed-in user's team editor, the picker if they are on several, or None."""
    own = _own_rosters()
    if len(own) > 1:
        return url_for('my_team')
    return url_for('manage_team', team_id=str(own[0]['_id'])) if own else None


app.jinja_env.globals['my_team_url'] = my_team_url


def _group_choices():
    """(slug, title) for every group, for the fundraising-group picker."""
    groups = sorted(_newest_season_docs({'kind': GROUP_KIND}).values(), key=team_sort_key)
    return [(g['team_number'], g.get('title') or g['team_number']) for g in groups]


def _group_slugs():
    return {slug for slug, _ in _group_choices()}


def fundraising_group():
    """The current-season group whose members run the fundraisers, or None."""
    slug = site().fundraisers.owner_group
    return _newest_season_docs({'kind': GROUP_KIND, 'team_number': slug}).get(slug)


def can_manage_fundraisers(user=None):
    """Editors and admins, plus everyone on the fundraising group's current roster."""
    user = user if user is not None else _session_user()
    if not user:
        return False
    if role_at_least(user.get('role', 'member'), 'editor'):
        return True
    group = fundraising_group()
    uid = str(user['_id'])
    return bool(group) and any(str(m.get('user_id') or '') == uid for m in group.get('members') or [])


app.jinja_env.globals['can_manage_fundraisers'] = can_manage_fundraisers


@app.route('/manage/fundraisers')
@login_required
def manage_fundraisers():
    user = _session_user()
    if not can_manage_fundraisers(user):
        flash('Only the fundraising group can edit fundraisers.', 'error')
        return redirect(url_for('my_team'))
    return render_template('site_editor.html', active_page='my_team',
                           **_site_editor_context((site_content.SECTION_MAP['fundraisers'],)),
                           gallery_keys=[], fundraiser_editor=True,
                           group_choices=_group_choices(),
                           can_pick_group=role_at_least(user.get('role', 'member'), 'editor'))


# --- Your account ------------------------------------------------------------------

def _account_user():
    return db['users'].find_one({'username': session['user']})


# Colours someone can pick for their initials avatar. The first is the default.
AVATAR_TONES = ('gold', 'maroon', 'rose', 'teal', 'navy', 'plum', 'forest', 'slate')
# Where sign-in lands when no page asked for it: endpoint -> label.
START_PAGES = {'index': 'Home', 'resources': 'Member Hub', 'my_team': 'My team', 'events_page': 'Events'}


def _start_page_url(user):
    page = user.get('start_page')
    return url_for(page) if page in START_PAGES else url_for('index')


# Account events shown on the account page's activity list.
ACCOUNT_ACTIVITY_TYPES = ('password_change', 'password_reset', 'reset_link_generate', 'sign_out_everywhere',
                          'two_step_on', 'two_step_off', 'two_step_codes', 'two_step_backup_used',
                          'profile_update', 'device_sign_out', 'user_signup', 'user_approve')
ACCOUNT_ACTIVITY_SHOWN = 12


def _live_sessions(user):
    """The account's signed-in devices that can still get in, newest first.

    Entries outlive their sessions when a password change or role change bumps
    the version, a device signs out, or a cookie simply expires; all of those
    are dropped here rather than at each place that ends a session.
    """
    version, dead = user.get('session_version', 0), set(user.get('signed_out') or [])
    oldest = _utcnow() - app.permanent_session_lifetime
    stored = user.get('sessions') or []
    live = [s for s in stored
            if s.get('version', 0) == version and s.get('sid') not in dead and s.get('seen') and s['seen'] > oldest]
    if len(live) != len(stored):
        db['users'].update_one({'_id': user['_id']}, {'$set': {'sessions': live}})
    return sorted(live, key=lambda s: s['seen'], reverse=True)


def _device_rows(user):
    current = session.get('sid')
    rows = []
    for s in _live_sessions(user):
        label, kind = devices.describe(s.get('agent'))
        rows.append({'key': s.get('key'), 'label': label, 'kind': kind, 'ip': s.get('ip') or '',
                     'started': s.get('started'), 'seen': s['seen'], 'remember': s.get('remember'),
                     'current': s.get('sid') == current})
    rows.sort(key=lambda r: not r['current'])
    return rows


def _account_activity(user):
    found = db['activities'].find({'details.username': user['username'],
                                   'type': {'$in': list(ACCOUNT_ACTIVITY_TYPES)}}
                                  ).sort('timestamp', -1).limit(ACCOUNT_ACTIVITY_SHOWN)
    rows = []
    for a in found:
        _, title, _ = ACTIVITY_TYPES.get(a['type'], ('', a['type'], 'people'))
        actor = a.get('user')
        rows.append({'type': a['type'], 'title': title, 'when': a['timestamp'],
                     'by': actor if actor and actor not in (user['username'], 'System') else None})
    return rows


def _security_checks(user, two_step, backup_left):
    """(done, label, hint, anchor) for each thing that keeps the account safe."""
    changed = user.get('password_changed') or user.get('created_at')
    fresh = bool(changed) and _utcnow() - changed < datetime.timedelta(days=365)
    return [
        (two_step, 'Two-step sign-in', 'On' if two_step else 'Adds a phone code to every sign-in', 'two-step'),
        (two_step and backup_left >= 3, 'Backup codes',
         f'{backup_left} left' if two_step else 'Come with two-step sign-in', 'two-step'),
        (bool(user.get('email')), 'Email on file', user.get('email') or 'So an admin can reach you', 'profile'),
        (fresh, 'Fresh password', 'Changed in the last year' if fresh else 'Not changed in over a year',
         'password'),
    ]


app.add_template_filter(get_time_ago, 'ago')


@app.template_filter('short_date')
def short_date(value):
    """Oct 8, 2026; blank for a missing date."""
    return f'{value:%b} {value.day}, {value.year}' if value else ''


HISTORY_EVENTS_SHOWN = 12


def account_history(user):
    """This member's time in the club: rosters by season, and events they said they were going to.

    seasons: [{season, teams: [{label, number, group, roles, subteam, awards, url}]}], newest first;
    rosters saved before seasons existed come last under ''. A season where the robot
    team changed also carries moved_from / moved_to (people.team_moves). awards is the team's award total
    (robot teams only; awards are counted per team, not per season). went / going are past
    and upcoming events answered Going on their RSVP, newest and soonest first.
    """
    uid = str(user['_id'])
    by_season = {}
    for team in db['teams'].find({'members.user_id': uid}):
        card = next((m for m in team.get('members') or [] if str(m.get('user_id') or '') == uid), {})
        by_season.setdefault(team.get('season') or '', []).append({
            'label': (team.get('title') or team['team_number']) if is_group(team) else team['team_number'],
            'number': team['team_number'], 'group': is_group(team), 'nickname': team.get('nickname') or '',
            'roles': member_roles(card), 'subteam': (card.get('subteam') or '').strip(), 'awards': 0,
            'url': url_for('team_page', team_number=team['team_number'], season=team.get('season') or None)})
    numbers = {t['number'] for teams in by_season.values() for t in teams if not t['group']}
    totals = {}
    for row in db['awards'].find({'team_number': {'$in': list(numbers)}}, {'team_number': 1, 'count': 1}):
        totals[row['team_number']] = totals.get(row['team_number'], 0) + int(row.get('count') or 0)
    for teams in by_season.values():
        for t in teams:
            t['awards'] = 0 if t['group'] else totals.get(t['number'], 0)
        teams.sort(key=lambda t: (t['group'], t['label'].lower()))
    seasons = people.team_moves([{'season': s, 'teams': by_season[s]}
                                 for s in sorted(by_season, key=lambda s: (s != '', s), reverse=True)])

    now = club_now()
    went, going = [], []
    for row in db['competitions'].find({f'rsvps.{uid}.status': 'going'}).sort('date', -1):
        item = events.event_item(row)
        if item:
            (going if item['end'] >= now else went).append(item)
    return {'seasons': seasons, 'went': went[:HISTORY_EVENTS_SHOWN], 'went_total': len(went),
            'going': list(reversed(going)), 'team_count': len({t['number'] for s in seasons for t in s['teams']})}


def _render_account(user, status=200, **extra):
    if not _profiles_reconciled:
        _reconcile_profiles()
        user = _account_user()
    pending = user.get('totp_pending')
    two_step, backup_left = bool(user.get('totp_secret')), len(user.get('totp_backup') or [])
    checks = _security_checks(user, two_step, backup_left)
    return render_template(
        'account.html', active_page='account', account=user,
        two_step=two_step, backup_left=backup_left,
        setup_secret=pending,
        setup_uri=totp.provisioning_uri(pending, user['username'], site().general.short_name) if pending else None,
        checks=checks, checks_done=sum(1 for c in checks if c[0]),
        devices=_device_rows(user), activity=_account_activity(user), rosters=_own_rosters(),
        history=account_history(user),
        full_name_max=FULL_NAME_MAX, password_min=PASSWORD_MIN_LENGTH,
        avatar_tones=AVATAR_TONES, start_pages=START_PAGES, photo_types=sorted(MEMBER_UPLOAD_EXTENSIONS),
        discord_ready=discord_bot.linking_ready(), **extra), status


def _password_attempt_ok(user, password):
    """Check the current password for an account change, with the same lockout as sign-in.
    Returns an error message, or None when the password is right."""
    key, ip = f"account:{user['username'].lower()}", _client_ip()
    wait = _lockout_minutes(key, ip)
    if wait:
        return f'Too many wrong passwords. Try again in {wait} minute{"s" if wait != 1 else ""}.'
    if not bcrypt.checkpw(password.encode('utf-8'), user['password']):
        _record_attempt(key, ip)
        return 'Your current password is not right.'
    _clear_attempts(key, ip)
    return None


def _bump_session_version(user):
    """Sign out every other session for this account and keep this one signed in."""
    updated = db['users'].find_one_and_update({'_id': user['_id']}, {'$inc': {'session_version': 1}},
                                              projection={'session_version': 1}, return_document=True)
    session['session_version'] = updated['session_version']
    # Carry this device's entry in the device list over to the new version.
    db['users'].update_one({'_id': user['_id'], 'sessions.sid': session.get('sid')},
                           {'$set': {'sessions.$.version': updated['session_version']}})


@app.route('/account')
@login_required
def account():
    return _render_account(_account_user())


@app.route('/account/password', methods=['POST'])
@login_required
def account_password():
    user = _account_user()
    password, confirm = request.form.get('new_password', ''), request.form.get('confirm_password', '')
    error = _password_attempt_ok(user, request.form.get('current_password', ''))
    if not error and len(password) < PASSWORD_MIN_LENGTH:
        error = f'Your new password needs at least {PASSWORD_MIN_LENGTH} characters.'
    elif not error and _password_length_error(password):
        error = _password_length_error(password, 'Your new password')
    elif not error and password != confirm:
        error = "The new passwords don't match."
    if error:
        return _render_account(user, 400, password_error=error)
    db['users'].update_one({'_id': user['_id']},
                           {'$set': {'password': bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()),
                                     'password_changed': _utcnow()}})
    _bump_session_version(user)
    db['password_resets'].delete_many({'user_id': user['_id']})
    log_activity('password_change', f"{user['username']} changed their password",
                 user=user['username'], details={'username': user['username']})
    flash('Password changed. Any other devices were signed out.', 'success')
    return redirect(url_for('account'))


@app.route('/account/profile', methods=['POST'])
@login_required
def account_profile():
    user = _account_user()
    full_name = collapse_whitespace(request.form.get('full_name', ''))
    email = request.form.get('email', '').strip().lower()
    old_email = (user.get('email') or '').lower()
    tone = request.form.get('avatar_tone', user.get('avatar_tone') or AVATAR_TONES[0])
    error = None
    if len(full_name) > FULL_NAME_MAX:
        error = f'Your name must be {FULL_NAME_MAX} characters or fewer.'
    elif tone not in AVATAR_TONES:
        error = 'Pick one of the listed colours.'
    elif email != old_email:
        # The email is where an admin reaches you, so changing it takes the password.
        error = (_validate_account(user['username'], email, '', existing=user,
                                   require_password=False)
                 or _password_attempt_ok(user, request.form.get('current_password', '')))
    if error:
        return _render_account(user, 400, profile_error=error, profile_form=request.form)
    changes = {}
    if full_name != (user.get('full_name') or ''):
        changes['full_name'] = full_name
    if email != old_email:
        changes['email'] = email
    if tone != (user.get('avatar_tone') or AVATAR_TONES[0]):
        changes['avatar_tone'] = tone
    if not changes:
        flash('Nothing changed.', 'info')
        return redirect(url_for('account', _anchor='profile'))
    if 'email' in changes or 'avatar_tone' in changes:
        db['users'].update_one({'_id': user['_id']},
                               {'$set': {k: changes[k] for k in ('email', 'avatar_tone') if k in changes}})
    if 'full_name' in changes:
        # The name shows on every roster card linked to this account, so it changes there too.
        _sync_profile(user, full_name=full_name)
    log_activity('profile_update', f"{user['username']} updated their profile", user=user['username'],
                 details={'username': user['username'], 'fields': sorted(changes)})
    flash('Profile saved.', 'success')
    return redirect(url_for('account', _anchor='profile'))


@app.route('/account/photo', methods=['POST'])
@login_required
def account_photo():
    user = _account_user()
    file = request.files.get('photo')
    if not file or not file.filename:
        flash('Choose a photo to upload.', 'error')
        return redirect(url_for('account', _anchor='profile'))
    try:
        url = checked_upload(file, 'users', user['username'], allowed=MEMBER_UPLOAD_EXTENSIONS, stem='photo')
    except UserFacingError as e:
        flash(str(e), 'error')
        return redirect(url_for('account', _anchor='profile'))
    except Exception:
        logger.exception('Profile photo upload failed')
        flash('Upload failed. Try again in a moment.', 'error')
        return redirect(url_for('account', _anchor='profile'))
    _sync_profile(user, photo=url)
    log_activity('profile_update', f"{user['username']} changed their photo", user=user['username'],
                 details={'username': user['username'], 'fields': ['photo']})
    flash('Photo updated everywhere you appear.', 'success')
    return redirect(url_for('account', _anchor='profile'))


@app.route('/account/photo/remove', methods=['POST'])
@login_required
def account_photo_remove():
    user = _account_user()
    if user.get('photo'):
        _sync_profile(user, photo='')
        log_activity('profile_update', f"{user['username']} removed their photo", user=user['username'],
                     details={'username': user['username'], 'fields': ['photo']})
        flash('Photo removed.', 'success')
    return redirect(url_for('account', _anchor='profile'))


@app.route('/account/preferences', methods=['POST'])
@login_required
def account_preferences():
    user = _account_user()
    page = request.form.get('start_page', '')
    if page not in START_PAGES:
        flash('Pick one of the listed pages.', 'error')
        return redirect(url_for('account', _anchor='preferences'))
    db['users'].update_one({'_id': user['_id']}, {'$set': {'start_page': page}})
    flash(f'You will land on {START_PAGES[page]} after signing in.', 'success')
    return redirect(url_for('account', _anchor='preferences'))


@app.route('/account/devices/<key>/sign-out', methods=['POST'])
@login_required
def account_device_sign_out(key):
    user = _account_user()
    entry = next((s for s in user.get('sessions') or [] if s.get('key') == key), None)
    if not entry:
        flash('That device is already signed out.', 'info')
        return redirect(url_for('account', _anchor='devices'))
    db['users'].update_one({'_id': user['_id']},
                           {'$push': {'signed_out': {'$each': [entry['sid']], '$slice': -SIGNED_OUT_KEPT}},
                            '$pull': {'sessions': {'key': key}}})
    label, _ = devices.describe(entry.get('agent'))
    log_activity('device_sign_out', f"{user['username']} signed out {label}", user=user['username'],
                 details={'username': user['username'], 'device': label})
    if entry['sid'] == session.get('sid'):
        session.clear()
        flash('Signed out on this device.', 'success')
        return redirect(url_for('login'))
    flash(f'Signed out {label}.', 'success')
    return redirect(url_for('account', _anchor='devices'))


@app.route('/account/sign-out-everywhere', methods=['POST'])
@login_required
def account_sign_out_everywhere():
    user = _account_user()
    db['users'].update_one({'_id': user['_id']}, {'$inc': {'session_version': 1}, '$set': {'sessions': []}})
    log_activity('sign_out_everywhere', f"{user['username']} signed out everywhere",
                 user=user['username'], details={'username': user['username']})
    session.clear()
    flash('Signed out on every device, including this one.', 'success')
    return redirect(url_for('login'))


@app.route('/account/two-step/start', methods=['POST'])
@login_required
def account_two_step_start():
    user = _account_user()
    if user.get('totp_secret'):
        return redirect(url_for('account'))
    # Kept on the account, not in the cookie, until a code proves the app has it.
    db['users'].update_one({'_id': user['_id']}, {'$set': {'totp_pending': totp.new_secret()}})
    return redirect(url_for('account', _anchor='two-step'))


@app.route('/account/two-step/cancel', methods=['POST'])
@login_required
def account_two_step_cancel():
    db['users'].update_one({'username': session['user']}, {'$unset': {'totp_pending': ''}})
    return redirect(url_for('account', _anchor='two-step'))


def _store_backup_codes(user):
    codes = totp.new_backup_codes()
    db['users'].update_one({'_id': user['_id']},
                           {'$set': {'totp_backup': [totp.hash_backup_code(c) for c in codes]}})
    return codes


@app.route('/account/two-step/confirm', methods=['POST'])
@login_required
def account_two_step_confirm():
    user = _account_user()
    secret = user.get('totp_pending')
    if not secret or user.get('totp_secret'):
        return redirect(url_for('account'))
    step = totp.matching_step(secret, request.form.get('code', ''))
    if step is None:
        return _render_account(user, 400, two_step_error="That code didn't match. Use the newest code the "
                                                         "app shows and try again.")
    db['users'].update_one({'_id': user['_id']},
                           {'$set': {'totp_secret': secret, 'totp_last_step': step},
                            '$unset': {'totp_pending': ''}})
    codes = _store_backup_codes(user)
    # Anyone already signed in elsewhere got in without the code.
    _bump_session_version(user)
    log_activity('two_step_on', f"{user['username']} turned on two-step sign-in",
                 user=user['username'], details={'username': user['username']})
    return _render_account(_account_user(), backup_codes=codes)


@app.route('/account/two-step/backup-codes', methods=['POST'])
@login_required
def account_two_step_backup_codes():
    user = _account_user()
    if not user.get('totp_secret'):
        return redirect(url_for('account'))
    error = _password_attempt_ok(user, request.form.get('current_password', ''))
    if error:
        return _render_account(user, 400, two_step_error=error)
    codes = _store_backup_codes(user)
    log_activity('two_step_codes', f"{user['username']} made new backup codes",
                 user=user['username'], details={'username': user['username']})
    return _render_account(_account_user(), backup_codes=codes)


@app.route('/account/two-step/off', methods=['POST'])
@login_required
def account_two_step_off():
    user = _account_user()
    error = _password_attempt_ok(user, request.form.get('current_password', ''))
    if error:
        return _render_account(user, 400, two_step_error=error)
    db['users'].update_one({'_id': user['_id']},
                           {'$unset': {'totp_secret': '', 'totp_last_step': '', 'totp_backup': ''}})
    log_activity('two_step_off', f"{user['username']} turned off two-step sign-in",
                 user=user['username'], details={'username': user['username']})
    flash('Two-step sign-in is off.', 'success')
    return redirect(url_for('account', _anchor='two-step'))


@app.route('/admin/users/<id>/two-step-off', methods=['POST'])
@role_required('admin')
def admin_two_step_off(id):
    """For someone who lost their phone and their backup codes."""
    user = _find_by_id('users', id)
    if not user:
        flash('That account no longer exists.', 'error')
        return _admin_redirect('users')
    db['users'].update_one({'_id': user['_id']},
                           {'$unset': {'totp_secret': '', 'totp_last_step': '', 'totp_backup': '',
                                       'totp_pending': ''}})
    log_activity('two_step_off', f"Turned off two-step sign-in for {user['username']}",
                 details={'username': user['username']})
    flash(f"Two-step sign-in is off for {user['username']}. They can set it up again from their account.",
          'success')
    return _admin_redirect('users')


# --- Member pages ----------------------------------------------------------------
# /people/<user id>: a page each member writes for themselves (api/people.py), with
# their seasons, teams and awards from the club's records. Opened from a name on any
# team or group page and from the account chip in the side menu. Pages are for
# signed-in members unless the member makes theirs public and Site settings allow it. Keyed by the account id,
# never the username, so a link never gives away what someone signs in with.

VERIFIED_SEASONS_MAX = 8


def _person(user_id):
    """The active account behind a member page, or None."""
    if not ObjectId.is_valid(user_id):
        return None
    person = db['users'].find_one({'_id': ObjectId(user_id)})
    if not person or person.get('status', 'active') != 'active':
        return None
    return person


def _public_pages_allowed():
    """Club admins can turn public member pages off; each member's own choice is kept for when they turn it back on."""
    return bool(site().people.allow_public)


def _is_public(profile):
    return _public_pages_allowed() and profile['visibility'] == 'public'


def _can_view_person(person, viewer):
    return viewer is not None or _is_public(people.profile_view(person.get('profile')))


def _can_edit_person(person, viewer):
    return viewer is not None and (viewer['_id'] == person['_id'] or role_at_least(viewer.get('role'), 'admin'))


def _linkable_people():
    """Account ids whose page this viewer can open, looked up once per request."""
    if 'linkable_people' not in g:
        query = {'status': {'$nin': ['pending', 'rejected']}}
        if _session_user() is None:
            if not _public_pages_allowed():
                g.linkable_people = set()
                return g.linkable_people
            query['profile.visibility'] = 'public'
        g.linkable_people = {str(u['_id']) for u in db['users'].find(query, {'_id': 1})}
    return g.linkable_people


@app.template_global()
def person_href(member):
    """The member page for a roster card, or '' when it has no account or is hidden from this viewer."""
    uid = str((member or {}).get('user_id') or '')
    if not uid or uid not in _linkable_people():
        return ''
    return url_for('person_page', user_id=uid)


def _team_award_cases(history):
    """[(team number, [award rows with a count])] for the robot teams in a member's history."""
    numbers = list(dict.fromkeys(t['number'] for s in history['seasons'] for t in s['teams'] if not t['group']))
    cases = {n: [] for n in numbers}
    for row in db['awards'].find({'team_number': {'$in': numbers}}).sort(AWARD_ORDER):
        count = int(row.get('count') or 0)
        if count > 0:
            cases[row['team_number']].append({'title': row.get('title') or 'Award', 'count': count,
                                              'icon': row.get('icon') or AWARD_ICONS[0]})
    return [(n, rows) for n, rows in cases.items() if rows]


def _has_verifiable_seasons(person):
    return bool(robotevents.get_token()) and db['teams'].find_one(
        {'members.user_id': str(person['_id']), 'season': {'$nin': [None, '']}, **ROBOT_TEAMS}, {'_id': 1}) is not None


@app.route('/people/me')
@login_required
def my_person_page():
    return redirect(url_for('person_page', user_id=str(_session_user()['_id'])))


@app.route('/people/<user_id>')
def person_page(user_id):
    person = _person(user_id)
    if person is None:
        abort(404)
    viewer = _session_user()
    if not _can_view_person(person, viewer):
        return render_template('person.html', locked=True, active_page='people'), 403
    _reconcile_profiles()
    profile = people.profile_view(person.get('profile'))
    history = account_history(person)
    signed_in = viewer is not None
    first_year, _ = people.tenure(history['seasons'])
    honors = profile['honors']
    can_edit = _can_edit_person(person, viewer)
    # What the page's editors start from (people.js builds their rows from it).
    editor = {'profile': dict(profile, photos=[dict(p, src=get_image_url(p['path'])) for p in profile['photos']]),
              'teams': list(dict.fromkeys(t['label'] for s in history['seasons'] for t in s['teams']))
              } if can_edit else None
    return render_template(
        'person.html', active_page='people', person=person, profile=profile, history=history,
        name=_display_name(person), is_owner=signed_in and viewer['_id'] == person['_id'],
        can_edit=can_edit, editor=editor, signed_in=signed_in,
        public_allowed=_public_pages_allowed(), is_public=_is_public(profile),
        stats=people.stats(history, profile, show_events=signed_in),
        since=first_year, years_in=people.years_in(first_year, club_now().date()),
        current=history['seasons'][0]['teams'] if history['seasons'] else [],
        pinned=[h for h in honors if h['pinned']], honor_groups=people.honor_groups(honors),
        team_awards=_team_award_cases(history), verified=_has_verifiable_seasons(person),
        draft=people.activity_draft(site().general.club_name, history, profile),
        page_url=_public_url('person_page', user_id=str(person['_id'])),
        honor_kinds=people.HONOR_KINDS, skill_suggestions=people.SKILL_SUGGESTIONS,
        limits={k: getattr(people, k) for k in dir(people) if k.endswith('_MAX')},
        link_label=people.link_label, photo_types=sorted(MEMBER_UPLOAD_EXTENSIONS))


def _editable_person(user_id):
    """(person, None) when this viewer may change the page, else (None, JSON error response)."""
    person = _person(user_id)
    if person is None:
        return None, (jsonify({'error': 'Not found.'}), 404)
    if not _can_edit_person(person, _session_user()):
        return None, (jsonify({'error': 'Only the member can change their page.'}), 403)
    return person, None


def _log_person_edit(person, fields):
    viewer = _session_user()
    log_activity('profile_update', f"{viewer['username']} updated {person['username']}'s member page",
                 user=viewer['username'], details={'username': person['username'], 'fields': fields})


@app.route('/api/people/<user_id>/profile', methods=['POST'])
@login_required
def person_profile_save(user_id):
    person, error = _editable_person(user_id)
    if error:
        return error
    body = request.get_json(silent=True) or {}
    section = str(body.get('section') or '')
    try:
        fields = people.clean_section(section, body.get('data'), person.get('profile'))
    except people.ProfileError as e:
        return jsonify({'error': str(e)}), 400
    if section == 'visibility' and fields['visibility'] == 'public' and not _public_pages_allowed():
        return jsonify({'error': "The club's admins have turned off public member pages."}), 400
    db['users'].update_one({'_id': person['_id']}, {'$set': {f'profile.{k}': v for k, v in fields.items()}})
    _log_person_edit(person, [f'page:{section}'])
    return jsonify({'ok': True, 'saved': fields})


@app.route('/api/people/<user_id>/photos', methods=['POST', 'DELETE'])
@login_required
def person_photos(user_id):
    person, error = _editable_person(user_id)
    if error:
        return error
    photos = people.profile_view(person.get('profile'))['photos']
    if request.method == 'DELETE':
        path = str((request.get_json(silent=True) or {}).get('path') or '')
        if path not in {p['path'] for p in photos}:
            return jsonify({'error': 'That photo is not on this page.'}), 404
        db['users'].update_one({'_id': person['_id']}, {'$pull': {'profile.photos': {'path': path}}})
        if path.startswith('http'):
            _delete_blobs([path], 'member page photo')
        _log_person_edit(person, ['page:photos'])
        return jsonify({'ok': True})

    if len(photos) >= people.PHOTOS_MAX:
        return jsonify({'error': f'A page holds {people.PHOTOS_MAX} photos. Remove one first.'}), 400
    file = request.files.get('photo')
    if not file or not file.filename:
        return jsonify({'error': 'Choose a photo to upload.'}), 400
    caption = ' '.join(request.form.get('caption', '').split())[:people.CAPTION_MAX]
    try:
        url = checked_upload(file, 'users', person['username'], allowed=MEMBER_UPLOAD_EXTENSIONS, stem='gallery')
    except UserFacingError as e:
        return jsonify({'error': str(e)}), 400
    except Exception:
        logger.exception('Member page photo upload failed')
        return jsonify({'error': 'Upload failed. Try again in a moment.'}), 502
    db['users'].update_one({'_id': person['_id']}, {'$push': {'profile.photos': {'path': url, 'caption': caption}}})
    _log_person_edit(person, ['page:photos'])
    return jsonify({'ok': True, 'photo': {'path': url, 'caption': caption, 'src': get_image_url(url)}})


@app.route('/api/people/<user_id>/verified')
def person_verified(user_id):
    """Awards RobotEvents lists for each robot team-season this member was on.

    The page's "Verified" panel loads this after render, so a slow or missing
    RobotEvents never holds the page up. 204 when there is no token or nothing to show.
    """
    person = _person(user_id)
    if person is None or not _can_view_person(person, _session_user()):
        return jsonify({'error': 'Not found.'}), 404
    if not robotevents.get_token():
        return Response(status=204)
    docs = list(db['teams'].find({'members.user_id': str(person['_id']), 'season': {'$nin': [None, '']},
                                  **ROBOT_TEAMS}, {'team_number': 1, 'season': 1, 'robotevents_number': 1}))
    docs.sort(key=lambda t: t['season'], reverse=True)
    seasons = []
    for team in docs[:VERIFIED_SEASONS_MAX]:
        number = team.get('robotevents_number') or team['team_number']
        try:
            season = robotevents.season_id(db, team['season'])
            summary = robotevents.team_summary(db, number, season_id=season) if season else None
        except Exception:
            app.logger.exception('Verified awards failed for %s %s', number, team['season'])
            continue
        awards = [{'title': a.get('title') or '', 'event': a.get('event') or ''}
                  for a in (summary or {}).get('awards') or [] if a.get('title')]
        if awards:
            seasons.append({'season': team['season'], 'team': team['team_number'],
                            'url': robotevents.team_url(number), 'awards': awards})
    if not seasons:
        return Response(status=204)
    return jsonify({'seasons': seasons})


@app.route('/my-team')
@login_required
def my_team():
    user = _session_user()
    own = _own_rosters()
    editor = bool(user) and role_at_least(user.get('role', 'member'), 'editor')
    if editor or len(own) > 1:
        # Editors can open any team, and someone on a team and in a group has two pages,
        # so give them a list instead of guessing one: every season's rosters, by season.
        uid = str(user['_id'])
        teams = db['teams'].find({} if editor else {'members.user_id': {'$in': [uid, user['_id']]}},
                                 {'team_number': 1, 'title': 1, 'kind': 1, 'season': 1, 'nickname': 1,
                                  'members.user_id': 1})
        by_season = {}
        for t in teams:
            by_season.setdefault(t.get('season') or '', []).append({
                'url': url_for('manage_team', team_id=str(t['_id'])), 'group': is_group(t),
                'number': (t.get('title') if is_group(t) else t.get('team_number')) or 'Team',
                'nickname': t.get('nickname') or '', 'members': len(t.get('members') or []),
                'own': any(str(m.get('user_id') or '') == uid for m in t.get('members') or []),
                'sort': team_sort_key(t)})
        # Newest season first; teams with no season set go last.
        order = sorted((s for s in by_season if s), reverse=True) + ([''] if '' in by_season else [])
        this_season = current_season(club_now())
        seasons = [{'season': s, 'current': s == this_season,
                    'choices': sorted(by_season[s], key=lambda c: (not c['own'], c['sort']))} for s in order]
        return render_template('my_team.html', active_page='my_team', team_seasons=seasons, editor=editor)
    if own:
        return redirect(url_for('manage_team', team_id=str(own[0]['_id'])))
    return render_template('my_team.html', active_page='my_team')


@app.route('/manage/team/<team_id>')
@login_required
def manage_team(team_id):
    _ensure_member_ids()
    _reconcile_profiles()
    user = _session_user()
    team = _find_team(team_id)
    if not team:
        abort(404)
    can_admin, own, is_member = _team_access(team, user)
    if not (can_admin or is_member):
        flash('You can only edit your own team.', 'error')
        return render_template('my_team.html', active_page='my_team', forbidden=True), 403
    team['_id'] = str(team['_id'])
    team['specs'] = team.get('specs') or {}  # null in some older documents
    other_seasons = [{'label': d.get('season') or 'No season', 'url': url_for('manage_team', team_id=str(d['_id']))}
                     for d in db['teams'].find({'team_number': team.get('team_number'),
                                                '_id': {'$ne': ObjectId(team['_id'])}}, {'season': 1})]
    return render_template('team_editor.html', active_page='my_team', team=team,
                           can_admin=can_admin, own_member_id=own, other_seasons=other_seasons,
                           cards=[_card(m) | {'roles': ', '.join(m.get('roles') or []),
                                              'since': m.get('since') or ''}
                                  for m in team.get('members', [])],
                           subteams=subteam_names(), divisions=DIVISIONS, team_layouts=site_content.GROUP_LAYOUTS if is_group(team) else site_content.TEAM_LAYOUTS,
                           seasons=season_options(d.get('season') for d in db['teams'].find({}, {'season': 1})),
                           years=year_options(), months=month_suggestions(),
                           role_suggestions=ROLE_SUGGESTIONS, goal_suggestions=GOAL_SUGGESTIONS,
                           spec_suggestions=SPEC_SUGGESTIONS)


def _clean_team_field(field, value, label, limit, group=False):
    if field == 'notebook_link':
        return _clean_url(value, label)
    if field in ('since', 'worlds_appearances'):
        return _clean_year(value, label)
    if field in ('hidden', 'hide_cad'):
        return bool(value) or None
    if field == 'layout':
        # Blank means "use the site default", so it is removed rather than stored.
        if not value:
            return None
        if value not in (site_content.GROUP_LAYOUTS if group else site_content.TEAM_LAYOUTS):
            raise UserFacingError('Pick one of the listed layouts.')
        return value
    text = _clean_text(value, limit, label, required=(field == 'team_number'))
    if field in ('team_number', 'robotevents_number'):
        text = text.upper()
        if text and not TEAM_NUMBER_RE.fullmatch(text):
            raise UserFacingError(f'{label} can only use letters, digits and dashes, like 77628A.')
    if field == 'season' and text and not SEASON_RE.fullmatch(text):
        raise UserFacingError('Pick a season like 2026-27.')
    if field == 'division' and text and text not in DIVISIONS:
        raise UserFacingError('Pick a listed division.')
    return text


def _clean_group_field(field, value, label, limit):
    text = collapse_whitespace(_clean_text(value, limit, label, required=True))
    if field == 'title':
        return text
    slug = text.lower()
    if len(slug) > GROUP_SLUG_MAX or not GROUP_SLUG_RE.fullmatch(slug):
        raise UserFacingError('Use lowercase letters, digits and single dashes, like media or fundraising.')
    return slug


def _move_team_awards(old, new):
    """Carry award counters from one team number to another (after a rename).

    Counters stay put when another season still uses the old number. When the
    new number already has counters, counts for the same category are added
    together rather than leaving duplicate rows.
    """
    if not old or old == new or db['teams'].find_one({'team_number': old}, {'_id': 1}):
        seed_team_awards(new)
        return
    link_team_award_categories()
    existing = {a.get('category_id') or a.get('title'): a for a in db['awards'].find({'team_number': new})}
    for row in db['awards'].find({'team_number': old}):
        key = row.get('category_id') or row.get('title')
        if key in existing:
            db['awards'].update_one({'_id': existing[key]['_id']}, {'$inc': {'count': int(row.get('count') or 0)}})
            db['awards'].delete_one({'_id': row['_id']})
        else:
            db['awards'].update_one({'_id': row['_id']}, {'$set': {'team_number': new}})
    seed_team_awards(new)


@app.route('/api/team/<team_id>/field', methods=['POST'])
@login_required
def api_team_field(team_id):
    loaded, error = _load_team_for_edit(team_id)
    if error:
        return error
    team, user, can_admin, _ = loaded
    body = _json_body()
    field = body.get('field')

    if field in MEMBER_TEAM_FIELDS:
        label, limit = MEMBER_TEAM_FIELDS[field]
    elif field in ADMIN_TEAM_FIELDS:
        if not can_admin:
            return _json_error('Only editors and admins can change that.', 403)
        label, limit = ADMIN_TEAM_FIELDS[field]
    else:
        return _json_error('That field cannot be edited.' if can_admin else 'You cannot change that.',
                           400 if can_admin else 403)
    if field in (ROBOT_ONLY_FIELDS if is_group(team) else GROUP_ONLY_FIELDS):
        return _json_error(f"{'Groups' if is_group(team) else 'Robot teams'} don't have that field.")

    try:
        if is_group(team) and field in ('team_number', 'title'):
            value = (_clean_group_field(field, body.get('value'), 'Page address', GROUP_SLUG_MAX)
                     if field == 'team_number' else _clean_group_field(field, body.get('value'), label, limit))
        else:
            value = _clean_team_field(field, body.get('value'), label, limit, group=is_group(team))
    except UserFacingError as e:
        return _json_error(str(e))

    old = team.get('team_number') if field == 'team_number' else (
        team.get('specs', {}).get(field.split('.', 1)[1]) if field.startswith('specs.') else team.get(field))
    if field in ('team_number', 'season'):
        number = value if field == 'team_number' else team.get('team_number')
        season = value if field == 'season' else team.get('season')
        clash = db['teams'].find_one({'team_number': number, 'season': season or None,
                                      '_id': {'$ne': team['_id']}}, {'_id': 1})
        if clash:
            return _json_error(f'Another profile already uses {number} for {season or "no season"}.', 409)

    try:
        if value is None or (field in ADMIN_TEAM_FIELDS and value == ''):
            db['teams'].update_one({'_id': team['_id']}, {'$unset': {field: ''}})
        else:
            db['teams'].update_one({'_id': team['_id']}, {'$set': {field: value}})
    except DuplicateKeyError:
        return _json_error('Another profile already uses that team number and season.', 409)

    if field == 'team_number' and value != old and not is_group(team):
        _move_team_awards(old, value)
    if field == 'team_number' and value != old and is_group(team) and site().fundraisers.owner_group == old:
        db['site_metadata'].update_one({'_id': SITE_CONTENT_ID},
                                       {'$set': {'values.fundraisers.owner_group': value}}, upsert=True)
    if field in ('team_number', 'hidden'):
        refresh_auto_stats()
    _team_edit_log(team, user, label.lower(), old, value)
    return jsonify({'ok': True, 'value': value})


def _clean_goal(item, roster):
    """One goal row: name and progress, plus an optional note and the roster members
    who own it. Owners not on this roster are dropped; empty extras are not stored."""
    goal = {'name': _clean_text(item.get('name'), 120, 'Goal name'),
            'progress': _clamp_percent(item.get('progress'))}
    note = _clean_text(item.get('note'), GOAL_NOTE_MAX, 'Goal note')
    owners = item.get('owners') if isinstance(item.get('owners'), list) else []
    owners = [o for o in dict.fromkeys(str(o) for o in owners) if o in roster][:GOAL_OWNERS_MAX]
    if note:
        goal['note'] = note
    if owners:
        goal['owners'] = owners
    return goal


@app.route('/api/team/<team_id>/list/<kind>', methods=['POST'])
@login_required
def api_team_list(team_id, kind):
    if kind not in ('goals', 'journey'):
        return _json_error('Unknown list.', 404)
    loaded, error = _load_team_for_edit(team_id)
    if error:
        return error
    team, user, can_admin, _ = loaded
    if kind == 'journey' and not can_admin:
        return _json_error('Only editors and admins can change the journey.', 403)
    items = _json_body().get('items')
    if not isinstance(items, list) or len(items) > LIST_MAX_ITEMS:
        return _json_error(f'Send up to {LIST_MAX_ITEMS} rows.')
    try:
        if kind == 'goals':
            roster = {m.get('member_id') for m in team.get('members') or []} - {None, ''}
            cleaned = [_clean_goal(i, roster) for i in items if isinstance(i, dict)]
            cleaned = [g for g in cleaned if g['name']]
        else:
            cleaned = [{'date': _clean_text(i.get('date'), 40, 'Date'),
                        'title': _clean_text(i.get('title'), 120, 'Title'),
                        'description': _clean_text(i.get('description'), 1000, 'Description')}
                       for i in items if isinstance(i, dict)]
            cleaned = [j for j in cleaned if j['title']]
    except UserFacingError as e:
        return _json_error(str(e))
    db['teams'].update_one({'_id': team['_id']}, {'$set': {kind: cleaned}})
    _team_edit_log(team, user, kind)
    return jsonify({'ok': True, 'items': cleaned})


@app.route('/api/team/<team_id>/member/<member_id>', methods=['POST', 'DELETE'])
@login_required
def api_team_member(team_id, member_id):
    loaded, error = _load_team_for_edit(team_id)
    if error:
        return error
    team, user, can_admin, own = loaded
    member = next((m for m in team.get('members', []) if m.get('member_id') == member_id), None)
    if not member:
        return _json_error('That member is no longer on this team.', 404)

    if request.method == 'DELETE':
        if not can_admin:
            return _json_error('Only editors and admins can remove members.', 403)
        db['teams'].update_one({'_id': team['_id']}, {'$pull': {'members': {'member_id': member_id}}})
        _park_roster_card(member)
        if not member.get('user_id'):
            _delete_blobs([u for u in [member.get('photo')] if isinstance(u, str) and u.startswith('http')],
                          'a removed member')
        refresh_auto_stats()
        _team_edit_log(team, user, f"roster (removed {member.get('name')})")
        return jsonify({'ok': True})

    if not can_admin and member_id != own:
        return _json_error('You can only edit your own card.', 403)
    body = _json_body()
    field = body.get('field')
    if field not in MEMBER_CARD_FIELDS:
        return _json_error('That field cannot be edited.')
    label, limit = MEMBER_CARD_FIELDS[field]
    try:
        if field == 'since':
            value = _clean_year(body.get('value'), label)
        elif field == 'roles':
            text = _clean_text(body.get('value'), limit, label)
            value = [r.strip() for r in text.split(',') if r.strip()]
        else:
            value = _clean_text(body.get('value'), limit, label, required=(field == 'name'))
            # A card left on a sub-team that was since removed can keep it, but can't move to one.
            if field == 'subteam' and value and value != (member.get('subteam') or '').strip():
                value = _listed_subteam(value)
                if not value:
                    raise UserFacingError('Pick a sub-team from the About page list.')
    except UserFacingError as e:
        return _json_error(str(e))
    account = _linked_account(member) if field == 'name' else None
    if account:
        # Renaming a linked card renames the person everywhere they appear.
        _sync_profile(account, full_name=value)
    else:
        db['teams'].update_one({'_id': team['_id'], 'members.member_id': member_id},
                               {'$set': {f'members.$.{field}': value}})
    _team_edit_log(team, user, f"{member.get('name')}'s {label.lower()}", member.get(field), value)
    return jsonify({'ok': True, 'value': value})


@app.route('/api/team/<team_id>/member', methods=['POST'])
@login_required
def api_team_add_member(team_id):
    loaded, error = _load_team_for_edit(team_id)
    if error:
        return error
    team, user, can_admin, _ = loaded
    if not can_admin:
        return _json_error('Only editors and admins can add members.', 403)
    try:
        name = _clean_text(_json_body().get('name'), 100, 'Name', required=True)
    except UserFacingError as e:
        return _json_error(str(e))
    member = {'member_id': _new_member_id(), 'name': name, 'role': 'Member', 'user_id': '', 'photo': ''}
    db['teams'].update_one({'_id': team['_id']}, {'$push': {'members': member}})
    refresh_auto_stats()
    _team_edit_log(team, user, f'roster (added {name})')
    return jsonify({'ok': True, 'member': _card(member)})


TEAM_IMAGE_KINDS = ('hero_image', 'stl_file', 'member_photo')


@app.route('/api/team/<team_id>/image', methods=['POST', 'DELETE'])
@login_required
def api_team_image(team_id):
    loaded, error = _load_team_for_edit(team_id)
    if error:
        return error
    team, user, can_admin, own = loaded

    if request.method == 'DELETE':
        body = _json_body()
        kind, member_id = body.get('kind'), str(body.get('member_id') or '')
        if kind not in TEAM_IMAGE_KINDS:
            return _json_error('Say which image to remove.')
        if kind == 'stl_file' and not can_admin:
            return _json_error('Only editors and admins can remove the CAD model.', 403)
        if kind == 'member_photo':
            member = next((m for m in team.get('members', []) if m.get('member_id') == member_id), None)
            if not member:
                return _json_error('That member is no longer on this team.', 404)
            if not can_admin and member_id != own:
                return _json_error('You can only change your own photo.', 403)
            old = member.get('photo')
            account = _linked_account(member)
            if account:
                _sync_profile(account, photo='')
                old = None
            else:
                db['teams'].update_one({'_id': team['_id'], 'members.member_id': member_id},
                                       {'$set': {'members.$.photo': ''}})
        else:
            key = 'hero_image' if kind == 'hero_image' else 'stl_path'
            old = team.get(key)
            db['teams'].update_one({'_id': team['_id']}, {'$unset': {key: ''}})
        if isinstance(old, str) and old.startswith('http'):
            _delete_blobs([old], 'a removed image')
        _team_edit_log(team, user, {'hero_image': 'banner photo', 'stl_file': 'CAD model',
                                    'member_photo': 'a photo'}[kind] + ' (removed)')
        return jsonify({'ok': True})

    files = request.files
    try:
        if files.get('hero_image') and files['hero_image'].filename:
            member = None
            url = checked_upload(files['hero_image'], 'teams', team['team_number'],
                                 allowed=MEMBER_UPLOAD_EXTENSIONS, stem='hero')
            old, update, what = team.get('hero_image'), {'$set': {'hero_image': url}}, 'hero image'
            query = {'_id': team['_id']}
        elif files.get('stl_file') and files['stl_file'].filename:
            if not can_admin:
                return _json_error('Only editors and admins can upload the CAD model.', 403)
            member = None
            url = checked_upload(files['stl_file'], 'teams', team['team_number'], allowed={'stl'}, stem='model')
            old, update, what = team.get('stl_path'), {'$set': {'stl_path': url}}, 'CAD model'
            query = {'_id': team['_id']}
        elif files.get('member_photo') and files['member_photo'].filename:
            member_id = request.form.get('member_id', '')
            member = next((m for m in team.get('members', []) if m.get('member_id') == member_id), None)
            if not member:
                return _json_error('That member is no longer on this team.', 404)
            if not can_admin and member_id != own:
                return _json_error('You can only change your own photo.', 403)
            url = checked_upload(files['member_photo'], 'teams', team['team_number'], 'members',
                                 allowed=MEMBER_UPLOAD_EXTENSIONS, stem=member.get('name') or 'member')
            old, update, what = member.get('photo'), {'$set': {'members.$.photo': url}}, 'a photo'
            query = {'_id': team['_id'], 'members.member_id': member_id}
        else:
            return _json_error('Choose a file to upload.')
    except UserFacingError as e:
        return _json_error(str(e))
    except Exception:
        logger.exception('Team image upload failed')
        return _json_error('Upload failed. Try again in a moment.', 502)

    account = _linked_account(member) if what == 'a photo' else None
    if account:
        # A linked member's photo is their profile photo, on every roster and their account.
        _sync_profile(account, photo=url)
    else:
        db['teams'].update_one(query, update)
        if isinstance(old, str) and old.startswith('http'):
            _delete_blobs([old], 'a replaced image')
    _team_edit_log(team, user, what)
    return jsonify({'ok': True, 'url': get_image_url(url)})


MATCHES_CACHE_SECONDS = 300
MATCHES_CACHE_MAX = 64
_matches_cache = {}
_matches_cache_lock = threading.Lock()
_SEASON_LABEL = re.compile(r'^\d{4}-\d{2}$')
_EMPTY_FEED = {'season': None, 'teams': [], 'events': []}


@app.route('/api/matches')
def api_matches():
    """Proxy RobotEvents match data so the API key never reaches the browser.

    One season of matches, skills and rankings for every robot team, grouped by
    event (see robotevents.match_feed). ?team= narrows it to one team page's
    team and ?season= to the season that page shows. Results are cached for a
    few minutes per query: every visitor hitting this endpoint otherwise costs
    several upstream calls per team.
    """
    team = (request.args.get('team') or '').strip().upper()[:20]
    season = (request.args.get('season') or '').strip()
    if not _SEASON_LABEL.match(season):
        season = ''
    key = (team, season)
    with _matches_cache_lock:
        cached = _matches_cache.get(key)
        if cached and time.time() < cached['expires_at']:
            return jsonify(cached['payload'])

    payload = _fetch_matches(team, season)
    with _matches_cache_lock:
        if len(_matches_cache) >= MATCHES_CACHE_MAX:
            _matches_cache.clear()
        _matches_cache[key] = {'payload': payload, 'expires_at': time.time() + MATCHES_CACHE_SECONDS}
    return jsonify(payload)


def _fetch_matches(team_number='', season=''):
    # RobotEvents number -> site team number, for links back to team pages.
    if team_number:
        # Straight from the database so hidden teams' pages work too, using
        # the RobotEvents number saved for the season being shown.
        docs = [d for d in db['teams'].find({'team_number': team_number}) if not is_group(d)]
        if not docs:
            return _EMPTY_FEED
        doc = next((d for d in docs if d.get('season') == season),
                   max(docs, key=lambda d: d.get('season') or ''))
        teams = [doc]
    else:
        teams = [t for t in listed_teams() if not is_group(t)]
    pages = {(t.get('robotevents_number') or t['team_number']).upper(): t['team_number'] for t in teams}
    # "Competing since": a reused team number's older results belong to an earlier group.
    since = {(t.get('robotevents_number') or t['team_number']).upper(): t.get('since') for t in teams}
    try:
        feed = robotevents.match_feed(db, set(pages), season_label=season or None,
                                      seasons_to_try=robotevents.TEAM_FEED_SEASONS_TO_TRY if team_number
                                      else robotevents.FEED_SEASONS_TO_TRY,
                                      since=since)
    except Exception:
        logger.exception('Match feed failed')
        return _EMPTY_FEED
    for team in feed['teams']:
        team['page'] = pages.get(team['number'].upper())
    return feed

@app.route('/api/contact', methods=['POST'])
def api_contact():
    payload = request.get_json(silent=True) or {}

    # Honeypot: bots fill the hidden field. Look successful, store nothing.
    if (payload.get('website') or '').strip():
        return jsonify({'ok': True})

    ip = _client_ip()
    locked = _contact_lockout_minutes(ip)
    if locked:
        minute_word = 'minute' if locked == 1 else 'minutes'
        return jsonify({'error': f'Too many messages. Try again in {locked} {minute_word}.'}), 429

    cleaned, error = _validate_contact(payload)
    if error:
        return jsonify({'error': error}), 400

    _record_contact_attempt(ip)
    db['contact_messages'].insert_one({
        **cleaned,
        'status': 'new',
        'created_at': _utcnow(),
        'ip': ip,
        'user_agent': request.headers.get('User-Agent', '')[:200],
    })
    return jsonify({'ok': True})

CHAT_MESSAGE_MAX = 1000
CHAT_RATE_LIMIT = 20
CHAT_RATE_WINDOW = datetime.timedelta(minutes=10)
CHAT_TIMEOUT_SECONDS = 20
# Earlier turns sent with each message, so follow-ups like "what about the
# second one?" make sense. Capped by count and size: every character is paid
# for upstream, and the browser decides what it sends.
CHAT_HISTORY_TURNS = 6
CHAT_HISTORY_CHARS = 6000


def chat_history(raw):
    """The earlier turns worth sending upstream: well-formed, newest kept, within the caps."""
    if not isinstance(raw, list):
        return []
    turns = [{'role': t['role'], 'content': t['content'].strip()} for t in raw[-CHAT_HISTORY_TURNS:]
             if isinstance(t, dict) and t.get('role') in ('user', 'assistant')
             and isinstance(t.get('content'), str) and t['content'].strip()]
    kept, used = [], 0
    for turn in reversed(turns):
        used += len(turn['content'])
        if used > CHAT_HISTORY_CHARS:
            break
        kept.append(turn)
    kept.reverse()
    # Drop a leading reply: the model should see each answer after its question.
    while kept and kept[0]['role'] == 'assistant':
        kept.pop(0)
    return kept
CHAT_SYSTEM_PROMPT = ('You are Steven, the official AI assistant for the {club_name} (VEX V5 Team {team_number}). '
                      'Be helpful, enthusiastic about robotics, and concise.')


def chat_system_prompt():
    """The assistant's instructions plus the facts admins keep current in Site settings."""
    content = site()
    meeting = content.meeting
    facts = [f"The club meets {site_content.fmt_schedule(meeting)} in {meeting['room']} at {meeting['school']}.",
             f"The club email is {content.general.contact_email}.",
             f"Signed-in members have the {content.resources.hero_title} at /resources: this week's meeting and next "
             "competition, the team's links and guides, and a drivetrain calculator.",
             "Every competition, outreach event, fundraiser and meeting is on the events page at /events, "
             "which also offers a calendar feed to subscribe to.",
             "The alumni page at /alumni shows where former members went to college and work; alumni can send "
             "their own update from that page."]
    try:
        coming = [i for i in _calendar_sources(club_now()) if i['source'] == 'event'][:5]
    except Exception:
        logger.exception('chat_system_prompt: could not list upcoming events')
        coming = []
    if coming:
        facts.append('Upcoming events: ' + '; '.join(
            f"{i['name']} ({i['label'].lower()}) on {i['start']:%A, %B} {i['start'].day}"
            + (f" at {i['location']}" if i['location'] else '') for i in coming) + '.')
    if content.assistant.knowledge:
        facts.append(content.assistant.knowledge)
    intro = CHAT_SYSTEM_PROMPT.format(club_name=content.general.club_name, team_number=content.general.team_number)
    return intro + ' Facts you can rely on: ' + ' '.join(facts)


NEWSLETTER_RATE_LIMIT = 5
NEWSLETTER_RATE_WINDOW = datetime.timedelta(hours=1)
_newsletter_index_ready = False


def _ensure_newsletter_index():
    global _newsletter_index_ready
    if _newsletter_index_ready:
        return
    db['newsletter_subscribers'].create_index('email', unique=True)
    db['newsletter_subscribers'].create_index([('created_at', -1)])
    _newsletter_index_ready = True


@app.route('/api/newsletter', methods=['POST'])
def api_newsletter():
    """Store a footer newsletter signup.

    Re-subscribing is idempotent and reports success either way, so the form
    cannot be used to probe whether an address is already on the list.
    """
    payload = request.get_json(silent=True) or {}

    # Honeypot, same as the contact form.
    if (payload.get('website') or '').strip():
        return jsonify({'ok': True})

    email = payload.get('email')
    email = email.strip().lower() if isinstance(email, str) else ''
    if not email or len(email) > CONTACT_EMAIL_MAX or not _looks_like_email(email):
        return jsonify({'error': 'Please enter a valid email address.'}), 400

    retry_after = rate_limit('newsletter', _client_ip(),
                             NEWSLETTER_RATE_LIMIT, NEWSLETTER_RATE_WINDOW)
    if retry_after:
        return jsonify({'error': 'Too many signups from this network. Try again later.'}), 429

    _ensure_newsletter_index()
    db['newsletter_subscribers'].update_one(
        {'email': email},
        {'$setOnInsert': {'email': email,
                          'created_at': _utcnow(),
                          'unsubscribe_token': secrets.token_urlsafe(24)}},
        upsert=True)
    return jsonify({'ok': True, 'message': "You're on the list."})


@app.route('/unsubscribe/<token>', methods=['GET', 'POST'])
def unsubscribe(token):
    """GET asks, POST removes. Mail scanners open every link in a message, so
    removing on GET quietly unsubscribed people who never clicked."""
    if request.method == 'GET':
        found = db['newsletter_subscribers'].count_documents({'unsubscribe_token': token}, limit=1) > 0
        return _no_referrer(render_template('unsubscribe.html', active_page='unsubscribe',
                                            confirm=found, removed=False, token=token))
    removed = db['newsletter_subscribers'].delete_one({'unsubscribe_token': token})
    return _no_referrer(render_template('unsubscribe.html', active_page='unsubscribe',
                                        removed=removed.deleted_count > 0))


# Spreadsheets treat a cell starting with one of these as a formula, so an
# address like `=HYPERLINK("http://evil")@example.com` would execute when an
# admin opens the export. Prefixing a quote keeps the value as text.
CSV_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def csv_safe(value):
    text = '' if value is None else str(value)
    if text.startswith(CSV_FORMULA_PREFIXES):
        return "'" + text
    return text


@app.route('/admin/subscribers.csv')
@role_required('admin')
def admin_subscribers_csv():
    """Download the newsletter list so it can be pasted into a mail tool."""
    buffer = StringIO()
    writer = csv.writer(buffer)
    writer.writerow(['email', 'subscribed_at', 'unsubscribe_url'])
    rows = 0
    for sub in db['newsletter_subscribers'].find().sort('created_at', -1):
        created = sub.get('created_at')
        token = sub.get('unsubscribe_token')
        writer.writerow([csv_safe(sub.get('email', '')),
                         csv_safe(created.strftime('%Y-%m-%d %H:%M') if created else ''),
                         csv_safe(_public_url('unsubscribe', token=token) if token else '')])
        rows += 1
    log_activity('subscribers_export', f'Exported {rows} newsletter address{"es" if rows != 1 else ""}',
                 details={'count': rows})
    return Response(
        buffer.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': 'attachment; filename="newsletter-subscribers.csv"'})


@app.route('/api/chat', methods=['POST'])
def api_chat():
    """Proxy the chatbot upstream. Public, so it is capped and rate limited:
    without both, anyone could drain the API key with a loop."""
    data = request.get_json(silent=True) or {}
    user_message = (data.get('message') or '').strip() if isinstance(data.get('message'), str) else ''
    if not user_message:
        return jsonify({'error': 'No message provided'}), 400
    if len(user_message) > CHAT_MESSAGE_MAX:
        return jsonify({'error': f'Message must be {CHAT_MESSAGE_MAX} characters or fewer.'}), 400

    retry_after = rate_limit('chat', _client_ip(), CHAT_RATE_LIMIT, CHAT_RATE_WINDOW)
    if retry_after:
        minutes = max(1, math.ceil(retry_after / 60))
        return jsonify({
            'error': f'Steven needs a breather. Try again in {minutes} '
                     f'{"minute" if minutes == 1 else "minutes"}.'
        }), 429

    reply, error, status = steven_reply(user_message, chat_history(data.get('history')))
    if error:
        return jsonify({'error': error}), status
    return jsonify({'reply': reply})


def steven_reply(question, history=()):
    """Ask the assistant upstream. Returns (reply, error, HTTP status); the site chat and the Discord bot share it."""
    if not os.getenv('CHATBOT_API_KEY'):
        return '', 'The assistant is offline right now.', 503
    try:
        response = requests.post(
            os.getenv('CHATBOT_API_URL', "https://ai.hackclub.com/proxy/v1/chat/completions"),
            headers={"Authorization": f"Bearer {os.getenv('CHATBOT_API_KEY')}",
                     "Content-Type": "application/json"},
            json={"model": os.getenv('CHATBOT_MODEL', "gpt-4o-mini"),
                  "messages": [{"role": "system", "content": chat_system_prompt()},
                               *history,
                               {"role": "user", "content": question}]},
            timeout=CHAT_TIMEOUT_SECONDS)
        response.raise_for_status()
        return response.json()['choices'][0]['message']['content'], '', 200
    except requests.Timeout:
        logger.warning('steven_reply: upstream timed out')
        return '', 'Steven took too long to answer. Try again.', 504
    except Exception:
        logger.exception('steven_reply: upstream request failed')
        return '', 'Failed to process request', 502

# --- Discord bot -----------------------------------------------------------------------------
# Slash commands reach /api/discord/interactions as signed POSTs (api/discord_bot.py holds the
# protocol). Members link their Discord on the account page with Discord's own sign-in, so the
# bot acts as them: signing in to a meeting, RSVPing or taking a sign-up spot through the same
# helpers the Member Hub uses. Unlinked people only get what the public site shows.
DISCORD_EVENTS_SHOWN = 5
DISCORD_SHEETS_SHOWN = 5
DISCORD_ROSTER_SHOWN = 30
CSRF_EXEMPT_ENDPOINTS.add('discord_interactions')


def _discord_when(moment, style='f'):
    """A club wall-clock time as a Discord timestamp, which each reader sees in their own zone."""
    try:
        from zoneinfo import ZoneInfo
        return discord_bot.stamp(moment.replace(tzinfo=ZoneInfo(CLUB_TIMEZONE)), style)
    except Exception:
        return moment.strftime('%a %b %d, %I:%M %p')


def _discord_member(interaction):
    """The active club account linked to whoever sent this interaction, or None."""
    discord_id = discord_bot.user_id(interaction)
    if not discord_id:
        return None
    user = db['users'].find_one({'discord.id': discord_id})
    return user if user and _is_active(user) else None


def _discord_link_prompt():
    return discord_bot.message(
        'Connect your Discord to your club account first, then try again.',
        components=[discord_bot.row(discord_bot.button('Connect Discord', style='link',
                                                       url=_public_url('account') + '#discord'))],
        private=True)


def _event_rows_ahead(limit=None):
    now = club_now()
    cursor = db['competitions'].find({'date': {'$gte': now - datetime.timedelta(hours=12)}}).sort('date', 1)
    rows = [(r, events.event_item(r)) for r in cursor]
    rows = [(r, i) for r, i in rows if i and i['end'] >= now]
    return rows[:limit] if limit else rows


def _event_embed(row, item, uid=None):
    summary = rsvp_summary(row, uid, with_people=bool(uid))
    when = _discord_when(item['start'])
    lines = [f"**{item['label']}** · {when} ({_discord_when(item['start'], 'R')})"]
    if item['location']:
        lines.append(f"📍 {item['location']}")
    if item['details']:
        lines.append(item['details'])
    counts = summary['counts']
    fields = [('Going', str(counts['going']), True), ('Maybe', str(counts['maybe']), True)]
    if uid:
        going = [_display_name(p) for p in summary['people'] if p['status'] == 'going']
        if going:
            fields.append(('Who is going', ', '.join(going), False))
        mine = RSVP_CHOICES.get(summary['mine'])
        fields.append(('Your answer', mine or 'Not answered yet', False))
    return discord_bot.embed(item['name'], '\n'.join(lines), _public_url('event_page', event_id=item['id']), fields)


def _rsvp_buttons(item):
    return discord_bot.row(*[discord_bot.button(label, f"rsvp:{item['id']}:{status}",
                                                'success' if status == 'going' else 'secondary')
                             for status, label in RSVP_CHOICES.items()])


def _discord_events(interaction):
    rows = _event_rows_ahead(DISCORD_EVENTS_SHOWN)
    if not rows:
        return discord_bot.say('Nothing is on the calendar right now.', private=False)
    fields = [(i['name'], f"{i['label']} · {_discord_when(i['start'])}"
               + (f"\n📍 {i['location']}" if i['location'] else ''), False) for _, i in rows]
    return discord_bot.message(embeds=[discord_bot.embed(
        'Coming up', 'Use `/event` to see one and say if you are going.', _public_url('events_page'), fields)])


def _discord_event(interaction):
    row, item = _event_row_and_item(str(discord_bot.options(interaction).get('event') or ''))
    if not item:
        return discord_bot.say('That event is not on the calendar. Pick one from the list.')
    member = _discord_member(interaction)
    uid = str(member['_id']) if member else None
    open_now = item['end'] >= club_now()
    return discord_bot.message(embeds=[_event_embed(row, item, uid)],
                               components=[_rsvp_buttons(item)] if open_now else [], private=bool(uid))


def _discord_rsvp(interaction, event_id, status):
    member = _discord_member(interaction)
    if not member:
        return _discord_link_prompt()
    row, item = _event_row_and_item(event_id)
    if not item:
        return discord_bot.say('That event is no longer on the calendar.')
    if item['end'] < club_now():
        return discord_bot.say('That event is over.')
    status = '' if status == 'clear' else status
    if status and status not in RSVP_CHOICES:
        return discord_bot.say("Pick going, maybe or can't go.")
    row = _save_rsvp(row, str(member['_id']), status)
    note = f"You're down as **{RSVP_CHOICES[status]}**." if status else 'Your answer is cleared.'
    return discord_bot.message(note, embeds=[_event_embed(row, item, str(member['_id']))],
                               components=[_rsvp_buttons(item)], private=True)


def _discord_next(interaction):
    competition = next_competition(club_now())
    if not competition:
        return discord_bot.say('No competition is on the calendar yet.', private=False)
    item = events.event_item(competition)
    text = f"**{item['name']}** {_discord_when(item['start'], 'R')} · {_discord_when(item['start'])}"
    if item['location']:
        text += f"\n📍 {item['location']}"
    return discord_bot.message(embeds=[discord_bot.embed(
        'Next competition', text, _public_url('event_page', event_id=item['id']))])


def _attendance_summary(member):
    context = _attendance_context(member)
    lines = [f"**{context['attended']}** meetings and **{sheets.fmt_minutes(context['year_minutes'])}** this school year."]
    mine = context['mine']
    if context['window']:
        if not mine:
            lines.append("You haven't signed in today.")
        elif mine.get('out_at'):
            lines.append(f"Signed out today after {sheets.fmt_minutes(context['mine_minutes'])}.")
        else:
            lines.append(f"Signed in today, here for {sheets.fmt_minutes(context['mine_minutes'])} so far.")
    elif context['next_meeting']:
        lines.append(f"Next meeting {_discord_when(context['next_meeting'][0], 'R')}; sign-in opens an hour before.")
    return '\n'.join(lines)


def _discord_sign(interaction, action):
    member = _discord_member(interaction)
    if not member:
        return _discord_link_prompt()
    error = _attendance_action(member, action)
    if error:
        return discord_bot.say(error)
    done = {'in': "You're signed in. 👋", 'out': "You're signed out. See you next time!"}[action]
    return discord_bot.say(done + '\n' + _attendance_summary(member))


def _discord_attendance(interaction):
    member = _discord_member(interaction)
    if not member:
        return _discord_link_prompt()
    return discord_bot.say(_attendance_summary(member))


def _open_sheets():
    today = datetime.datetime.combine(club_now().date(), datetime.time())
    return list(db['signup_sheets'].find({'date': {'$gte': today}}).sort('date', 1))


def _discord_signups(interaction):
    sheet_rows = _open_sheets()[:DISCORD_SHEETS_SHOWN]
    if not sheet_rows:
        return discord_bot.say('No sign-up sheets are open right now.', private=False)
    member = _discord_member(interaction)
    names, uid = _member_names(), str(member['_id']) if member else ''
    embeds = []
    for sheet in sheet_rows:
        roles = sheets.role_view(sheet, names, uid)
        fields = [(f"{r['name']} · {r['taken']}/{r['slots']}" + (' ✅' if r['mine'] else ''),
                   ', '.join(p['name'] + (f" ({p['note']})" if p['note'] else '') for p in r['people'])
                   if member else f"{r['open_slots']} spots left", True) for r in roles]
        text = _discord_when(sheet['date']) + (f"\n📍 {sheet['location']}" if sheet.get('location') else '')
        if sheet.get('details'):
            text += '\n' + sheet['details']
        embeds.append(discord_bot.embed(sheet['title'], text, _public_url('resources') + '#sheets', fields))
    return discord_bot.message('Take a spot with `/signup`.', embeds=embeds[:10], private=bool(member))


def _discord_signup(interaction):
    member = _discord_member(interaction)
    if not member:
        return _discord_link_prompt()
    opts = discord_bot.options(interaction)
    sheet = _find_by_id('signup_sheets', str(opts.get('sheet') or ''))
    leave = bool(opts.get('leave'))
    error, _ = _sheet_signup(member, sheet, str(opts.get('role') or ''), not leave, opts.get('note') or '')
    if error:
        return discord_bot.say(error)
    role = next(r for r in sheet['roles'] if r['key'] == opts.get('role'))
    if leave:
        return discord_bot.say(f"You're off **{role['name']}** for {sheet['title']}.")
    return discord_bot.say(f"You're on **{role['name']}** for {sheet['title']} ({_discord_when(sheet['date'])}).")


def _discord_team(interaction):
    number = str(discord_bot.options(interaction).get('team') or '').strip()
    docs = list(db['teams'].find({'team_number': number}))
    if not docs:
        return discord_bot.say(f'No team called {number}. Pick one from the list.')
    team = max(docs, key=lambda d: d.get('season') or '')
    group = is_group(team)
    title = (team.get('title') or number) if group else f'Team {number}'
    members = roster_order(team.get('members') or [])
    roster = ', '.join((m.get('name') or 'Member') for m in members[:DISCORD_ROSTER_SHOWN])
    if len(members) > DISCORD_ROSTER_SHOWN:
        roster += f' and {len(members) - DISCORD_ROSTER_SHOWN} more'
    fields = [('Season', team.get('season') or '—', True), ('Members', str(len(members)), True)]
    if not group:
        won = sum(int(a.get('count') or 0) for a in db['awards'].find({'team_number': number}, {'count': 1}))
        fields.append(('Awards', str(won), True))
    fields.append(('Roster', roster or 'No one listed yet', False))
    return discord_bot.message(embeds=[discord_bot.embed(
        title, team.get('tagline') or team.get('description') or '', _public_url('team_page', team_number=number),
        fields)])


def _discord_person(interaction):
    person = _person(str(discord_bot.options(interaction).get('name') or ''))
    viewer = _discord_member(interaction)
    if person is None:
        return discord_bot.say('No member by that name. Pick one from the list.')
    if not _can_view_person(person, viewer):
        return discord_bot.say("That member's page is only for club members. Link your Discord to see it.")
    profile = people.profile_view(person.get('profile'))
    history = account_history(person)
    teams = ', '.join(t['label'] for t in history['seasons'][0]['teams']) if history['seasons'] else ''
    fields = [('Teams', teams or '—', True)]
    if profile['grad_year']:
        fields.append(('Class of', str(profile['grad_year']), True))
    if profile['skills']:
        fields.append(('Skills', ', '.join(profile['skills']), False))
    text = '\n'.join(x for x in (profile['headline'], profile['bio']) if x)
    return discord_bot.message(embeds=[discord_bot.embed(
        _display_name(person), text, _public_url('person_page', user_id=str(person['_id'])), fields)],
        private=not _is_public(profile))


def _discord_alumni(interaction):
    view = site_content.alumni_view(site().alumni.people)
    if not view['people']:
        return discord_bot.say('No alumni are listed yet.', private=False)
    text = (f"**{view['count']}** alumni from **{view['class_count']}** classes at **{view['school_count']}** schools; "
            f"{view['stem_percent']}% went into STEM.")
    fields = [(f"{p['name']} · {p['class_year']}", ', '.join(x for x in (p.get('school'), ', '.join(p['topic_list']))
                                                          if x) or 'Happy to help', True)
              for p in view['mentors'][:12]]
    return discord_bot.message(embeds=[discord_bot.embed(
        'Alumni', text + ('\n\nHappy to answer questions:' if fields else ''), _public_url('alumni'), fields)])


def _discord_hub(interaction):
    links = [('Member Hub', 'resources'), ('Events', 'events_page'), ('Member guide', 'guide_page'),
             ('My team', 'my_team'), ('Account', 'account')]
    return discord_bot.message(
        f"Everything for {site().general.short_name} members:",
        components=[discord_bot.row(*[discord_bot.button(label, style='link', url=_public_url(endpoint))
                                      for label, endpoint in links])])


def _discord_link(interaction):
    member = _discord_member(interaction)
    url = _public_url('account') + '#discord'
    if member:
        return discord_bot.message(f"You're linked to **{_display_name(member)}**. Manage it on your account page.",
                                   components=[discord_bot.row(discord_bot.button('Account', style='link', url=url))],
                                   private=True)
    return _discord_link_prompt()


# /asksteven spends the chatbot's API key, so it is held back three ways: a cooldown
# between one person's questions, an hourly cap per person, and a cap for the whole
# server so a crowd (or many throwaway accounts) can't drain it either.
STEVEN_COOLDOWN = datetime.timedelta(seconds=30)
STEVEN_USER_LIMIT = 10
STEVEN_USER_WINDOW = datetime.timedelta(hours=1)
STEVEN_SERVER_LIMIT = 40
STEVEN_SERVER_WINDOW = datetime.timedelta(minutes=10)


def _wait_text(seconds):
    if seconds < 90:
        return f'{seconds} seconds'
    minutes = math.ceil(seconds / 60)
    return f'{minutes} minutes'


def _steven_hold(interaction):
    """Why this question has to wait, or '' when it can go upstream. Each check records a hit."""
    who = f'discord:{discord_bot.user_id(interaction)}'
    wait = rate_limit('steven_cooldown', who, 1, STEVEN_COOLDOWN)
    if wait:
        return f'Steven is still catching his breath. Ask again in {_wait_text(wait)}.'
    wait = rate_limit('steven_user', who, STEVEN_USER_LIMIT, STEVEN_USER_WINDOW)
    if wait:
        return f"You've asked {STEVEN_USER_LIMIT} questions this hour. Try again in {_wait_text(wait)}."
    wait = rate_limit('steven_server', 'discord', STEVEN_SERVER_LIMIT, STEVEN_SERVER_WINDOW)
    if wait:
        return f'Steven is swamped right now. Try again in {_wait_text(wait)}.'
    return ''


def _discord_ask_steven(interaction):
    question = ' '.join(str(discord_bot.options(interaction).get('question') or '').split())
    if not question:
        return discord_bot.say('Ask Steven a question.')
    if len(question) > CHAT_MESSAGE_MAX:
        return discord_bot.say(f'Keep it under {CHAT_MESSAGE_MAX} characters.')
    hold = _steven_hold(interaction)
    if hold:
        return discord_bot.say(hold)
    # The model can take longer than Discord's 3 seconds, so the reply is deferred and
    # filled in once it arrives, all inside this request.
    if not discord_bot.defer(interaction):
        return discord_bot.say('Discord did not take the question. Try again.')
    reply, error, _ = steven_reply(question)
    discord_bot.edit_reply(interaction, f'> {discord_bot.clip(question, 300)}\n\n{reply or error}')
    return None


DISCORD_COMMANDS = {
    'asksteven': _discord_ask_steven,
    'events': _discord_events, 'event': _discord_event, 'next': _discord_next,
    'rsvp': lambda i: _discord_rsvp(i, str(discord_bot.options(i).get('event') or ''),
                                    str(discord_bot.options(i).get('answer') or '')),
    'signin': lambda i: _discord_sign(i, 'in'), 'signout': lambda i: _discord_sign(i, 'out'),
    'attendance': _discord_attendance, 'signups': _discord_signups, 'signup': _discord_signup,
    'team': _discord_team, 'member': _discord_person, 'alumni': _discord_alumni,
    'hub': _discord_hub, 'link': _discord_link,
}


def _discord_autocomplete(interaction):
    command = (interaction.get('data') or {}).get('name')
    field, text = discord_bot.focused(interaction)
    match = discord_bot.matches
    if field == 'event':
        return discord_bot.choices((f"{i['name']} · {i['start']:%b %d}", i['id'])
                                   for _, i in _event_rows_ahead() if match(text, i['name'], i['location']))
    if command == 'signup' and field == 'sheet':
        return discord_bot.choices((f"{s['title']} · {s['date']:%b %d}", str(s['_id']))
                                   for s in _open_sheets() if match(text, s['title']))
    if command == 'signup' and field == 'role':
        sheet = _find_by_id('signup_sheets', str(discord_bot.options(interaction).get('sheet') or ''))
        roles = sheets.role_view(sheet, _member_names(), '') if sheet else []
        return discord_bot.choices((f"{r['name']} · {r['open_slots']} left", r['key'])
                                   for r in roles if match(text, r['name']))
    if field == 'team':
        teams = {t['team_number']: t for t in listed_teams()}
        return discord_bot.choices((t.get('title') or n if is_group(t) else f'Team {n}', n)
                                   for n, t in teams.items() if match(text, n, t.get('title')))
    if field == 'name':
        viewer = _discord_member(interaction)
        rows = db['users'].find({'status': {'$nin': ['pending', 'rejected']}},
                                {'username': 1, 'full_name': 1, 'profile.visibility': 1})
        found = [(_display_name(u), str(u['_id'])) for u in rows
                 if (viewer or _can_view_person(u, None)) and match(text, _display_name(u))]
        return discord_bot.choices(sorted(found, key=lambda p: p[0].lower()))
    return discord_bot.choices([])


@app.route('/api/discord/interactions', methods=['POST'])
def discord_interactions():
    if not discord_bot.interactions_ready():
        return jsonify({'error': 'The Discord bot is not set up.'}), 503
    body = request.get_data()
    if not discord_bot.verify(request.headers.get('X-Signature-Ed25519', ''),
                              request.headers.get('X-Signature-Timestamp', ''), body):
        return jsonify({'error': 'Bad signature.'}), 401
    interaction = json.loads(body or b'{}')
    kind = interaction.get('type')
    if kind == discord_bot.PING:
        return jsonify({'type': discord_bot.PONG})
    if kind == discord_bot.AUTOCOMPLETE:
        return jsonify(_discord_autocomplete(interaction))
    if kind == discord_bot.COMPONENT:
        parts = str((interaction.get('data') or {}).get('custom_id') or '').split(':')
        if len(parts) == 3 and parts[0] == 'rsvp':
            return jsonify(_discord_rsvp(interaction, parts[1], parts[2]))
        return jsonify(discord_bot.say('That button is out of date.'))
    if kind == discord_bot.COMMAND:
        handler = DISCORD_COMMANDS.get((interaction.get('data') or {}).get('name'))
        if handler:
            try:
                reply = handler(interaction)
                # None: the handler already answered through Discord's callback (a deferred reply).
                return jsonify(reply) if reply is not None else ('', 202)
            except Exception:
                logger.exception('Discord command failed')
                return jsonify(discord_bot.say('Something went wrong. Try again in a minute.'))
        return jsonify(discord_bot.say('The bot does not know that command yet.'))
    return jsonify({'error': 'Unknown interaction.'}), 400


def _discord_redirect_uri():
    return _public_url('account_discord_callback')


@app.route('/account/discord/connect', methods=['POST'])
@login_required
def account_discord_connect():
    if not discord_bot.linking_ready():
        flash('Discord linking is not set up yet. Ask an admin.', 'error')
        return redirect(url_for('account') + '#discord')
    session['discord_state'] = secrets.token_urlsafe(24)
    return redirect(discord_bot.authorize_url(_discord_redirect_uri(), session['discord_state']))


@app.route('/account/discord/callback')
@login_required
def account_discord_callback():
    back = redirect(url_for('account') + '#discord')
    state = session.pop('discord_state', '')
    if request.args.get('error'):
        flash('Discord linking was cancelled.', 'error')
        return back
    if not state or not hmac.compare_digest(state, str(request.args.get('state') or '')):
        flash('That Discord link expired. Try again.', 'error')
        return back
    identity = discord_bot.fetch_identity(str(request.args.get('code') or ''), _discord_redirect_uri())
    if not identity:
        flash("Discord didn't confirm your account. Try again.", 'error')
        return back
    user = _account_user()
    # One club account per Discord account: linking here unlinks it anywhere else.
    db['users'].update_many({'discord.id': identity['id'], '_id': {'$ne': user['_id']}}, {'$unset': {'discord': ''}})
    db['users'].update_one({'_id': user['_id']}, {'$set': {'discord': dict(identity, linked_at=_utcnow())}})
    log_activity('discord_link', f"{user['username']} linked Discord account {identity['username']}",
                 user=user['username'])
    flash(f"Discord linked as {identity['global_name'] or identity['username']}.", 'success')
    return back


@app.route('/account/discord/disconnect', methods=['POST'])
@login_required
def account_discord_disconnect():
    user = _account_user()
    db['users'].update_one({'_id': user['_id']}, {'$unset': {'discord': ''}})
    log_activity('discord_link', f"{user['username']} unlinked Discord", user=user['username'])
    flash('Discord unlinked.', 'success')
    return redirect(url_for('account') + '#discord')


@app.context_processor
def inject_user():
    return dict(current_user=session.get('user'), current_account=_session_user)

STATIC_PUBLIC_PAGES = [
    ('index', 1.0, 'daily'),
    ('about', 0.8, 'monthly'),
    ('achievements', 0.8, 'weekly'),
    ('events_page', 0.8, 'daily'),
    ('alumni', 0.6, 'monthly'),
    ('donate', 0.7, 'monthly'),
    ('contact', 0.6, 'monthly'),
    ('safety_quiz', 0.5, 'yearly'),
    ('privacy', 0.3, 'yearly'),
    ('credits_page', 0.3, 'yearly'),
]

GOOGLE_SITE_VERIFICATION = 'googleb1225e3231cfbee0.html'


@app.route(f'/{GOOGLE_SITE_VERIFICATION}')
def google_site_verification():
    # Google Search Console fetches this file from the site root to prove ownership.
    return send_from_directory(_root, GOOGLE_SITE_VERIFICATION, mimetype='text/html')


def club_jsonld():
    """schema.org data about the club for search engines and AI crawlers, on every page."""
    general, meeting = site().general, site().meeting
    number = general.team_number
    names = [general.short_name, f'Team {number}', f'{general.short_name} {number}', f'VEX Team {number}']
    return {
        '@context': 'https://schema.org',
        '@type': 'SportsTeam',
        'name': general.club_name,
        'alternateName': [n for n in dict.fromkeys(names) if n != general.club_name],
        'description': general.ai_summary,
        'slogan': general.tagline,
        'sport': 'VEX V5 Robotics Competition',
        'url': _public_url('index'),
        'logo': _public_url('static', filename='assets/icons/apple-touch-icon.png'),
        'image': _public_url('static', filename='assets/photos/hero.jpg'),
        'email': general.contact_email,
        'location': {
            '@type': 'Place',
            'name': meeting['school'],
            'address': {'@type': 'PostalAddress', 'addressLocality': general.town,
                        'addressRegion': general.region, 'addressCountry': 'US'},
        },
        'areaServed': ', '.join(p for p in (general.area, general.region) if p),
        'sameAs': [url for _, _, url in site_content.social_links(site().social.links)],
        'knowsAbout': ['VEX Robotics', 'Robotics', 'STEM', 'Engineering', 'Programming', 'CAD'],
    }


app.jinja_env.globals['club_jsonld'] = club_jsonld


@app.route('/llms.txt')
def llms_txt():
    """A plain-text summary of the club for AI assistants (llmstxt.org), built from live data."""
    general, meeting = site().general, site().meeting
    view = achievements_view()
    teams = [t for t in listed_teams() if not is_group(t)]
    lines = [f'# {general.club_name}', '', f'> {general.ai_summary}', '', '## Facts', '',
             f'- VEX Robotics Competition team number: {general.team_number}',
             '- School: ' + ', '.join(p for p in (meeting['school'], general.town, general.area, general.region) if p),
             f'- Meets: {site_content.fmt_schedule(meeting)} in {meeting["room"]}',
             f'- Contact: {general.contact_email}']
    if teams:
        lines.append('- Robot teams: ' + ', '.join(
            t['team_number'] + (f" ({t['nickname']})" if t.get('nickname') else '') for t in teams))
    if view['total']:
        lines.append(f"- Competition awards won: {view['total']} ("
                     + ', '.join(f"{a['count']}× {a['title']}" for a in view['earned']) + ')')
    for label, _, url in site_content.social_links(site().social.links):
        lines.append(f'- {label}: {url}')
    upcoming = [i for i in _calendar_sources(club_now()) if i['source'] == 'event'][:6]
    if upcoming:
        lines += ['', '## Upcoming events', '']
        lines += [f"- {i['start']:%A, %B} {i['start'].day}, {i['start'].year}: {i['name']} ({i['label'].lower()})"
                  + (f", {i['location']}" if i['location'] else '') for i in upcoming]
    lines += ['', '## Pages', '',
              f"- [About]({_public_url('about')}): mission, values, sub-teams and culture",
              f"- [Achievements]({_public_url('achievements')}): every award, the competition log and live results",
              f"- [Events]({_public_url('events_page')}): competitions, outreach, fundraisers and meetings, "
              f"with a calendar feed at {_public_url('events_ics')}",
              f"- [Alumni]({_public_url('alumni')}): where former members went to college and work",
              f"- [Support us]({_public_url('donate')}): donations and sponsorship levels",
              f"- [Contact]({_public_url('contact')}): join the club, sponsor us, or invite us to an event"]
    lines += [f"- [Team {t['team_number']}]({_public_url('team_page', team_number=t['team_number'])}): "
              'robot, members, awards and match results' for t in teams]
    return Response('\n'.join(lines) + '\n', mimetype='text/plain')


@app.route('/robots.txt')
def robots_txt():
    lines = [
        'User-agent: *',
        'Allow: /',
        'Disallow: /admin',
        'Disallow: /manage/',
        'Disallow: /login',
        'Disallow: /logout',
        'Disallow: /api/',
        'Disallow: /unsubscribe/',
        # Members-only pages send crawlers to the sign-in page, so keep them out of the index.
        *(f'Disallow: {url_for(endpoint)}' for _, endpoint, _, _, members in SEARCH_PAGES if members),
        f"Sitemap: {url_for('sitemap_xml', _external=True)}",
    ]
    return Response('\n'.join(lines), mimetype='text/plain')

@app.route('/sitemap.xml')
def sitemap_xml():
    urls = []
    construction = site().construction

    def hidden(endpoint):
        # A page showing the under construction notice answers 503; keep it out of the index.
        return site_content.under_construction(construction, endpoint)

    for endpoint, priority, changefreq in STATIC_PUBLIC_PAGES:
        if hidden(endpoint):
            continue
        urls.append({
            'loc': url_for(endpoint, _external=True),
            'priority': priority,
            'changefreq': changefreq,
        })
    for team in [] if hidden('team_page') else listed_teams():
        urls.append({
            'loc': url_for('team_page', team_number=team['team_number'], _external=True),
            'priority': 0.6,
            'changefreq': 'weekly',
        })
    for item in [] if hidden('events_page') else _calendar_sources(club_now()):
        if item['source'] == 'event':
            urls.append({'loc': url_for('event_page', event_id=item['id'], _external=True),
                         'priority': 0.5, 'changefreq': 'weekly'})

    xml_parts = ['<?xml version="1.0" encoding="UTF-8"?>',
                 '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for u in urls:
        xml_parts.append(
            f"<url><loc>{u['loc']}</loc><changefreq>{u['changefreq']}</changefreq>"
            f"<priority>{u['priority']}</priority></url>"
        )
    xml_parts.append('</urlset>')
    return Response('\n'.join(xml_parts), mimetype='application/xml')

SERVER_ERROR_TEXT = 'Something went wrong on the server. Try again in a moment.'


# JSON callers (admin.js, team-editor.js) show the 'error' text; an HTML error
# page there used to surface only as "Save failed (500)."
@app.errorhandler(404)
def page_not_found(e):
    if _wants_json():
        return jsonify({'error': 'Not found.'}), 404
    return render_template('404.html'), 404

@app.errorhandler(405)
def method_not_allowed(e):
    if _wants_json():
        return jsonify({'error': 'That action is not supported here.'}), 405
    # The same card as a rejected form: Werkzeug's bare page was the only unstyled one left.
    response = app.make_response((render_template(
        '400.html', code=405, title='Not Allowed', heading="That Doesn't Work Here",
        message='This address only answers a form or button on the site, so opening it directly does nothing. '
                'Nothing was changed.'), 405))
    if getattr(e, 'valid_methods', None):
        response.headers['Allow'] = ', '.join(e.valid_methods)
    return response

@app.errorhandler(500)
def internal_server_error(e):
    logger.exception("Internal server error: %s", e)
    if _wants_json():
        return jsonify({'error': SERVER_ERROR_TEXT}), 500
    return render_template('500.html'), 500

@app.errorhandler(Exception)
def handle_unexpected_error(e):
    # Let Flask's own HTTP errors (404, 400, 413, ...) keep their status and
    # their dedicated handlers instead of collapsing everything into a 500.
    if isinstance(e, HTTPException):
        return e
    logger.exception("Unhandled exception: %s", e)
    if _wants_json():
        return jsonify({'error': SERVER_ERROR_TEXT}), 500
    return render_template('500.html'), 500

# A static URL without the current version (an image named from a stylesheet, a
# hand-typed link) can't be told apart from an older copy, so it is only kept briefly.
STATIC_UNVERSIONED_MAX_AGE = 3600


@app.after_request
def add_static_cache_headers(response):
    if not request.path.startswith('/static/'):
        return response
    if response.status_code not in (200, 206, 304):
        # A missing file cached as `immutable` stayed missing for a year after it was added.
        response.headers['Cache-Control'] = 'no-cache'
        return response
    filename = (request.view_args or {}).get('filename') or ''
    if request.args.get('v') == _static_version(filename) != '0':
        response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    else:
        response.headers['Cache-Control'] = f'public, max-age={STATIC_UNVERSIONED_MAX_AGE}'
    return response

if __name__ == '__main__':
    # The Werkzeug debugger executes code from the browser; only opt in.
    app.run(debug=os.getenv('FLASK_DEBUG') == '1')