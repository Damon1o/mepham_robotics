// Site settings (/admin/site, page_editor.html) and the fundraiser editor: every setting saves itself.
//
// Each .setting-row carries data-key ("section.field") and data-kind. Single
// values save on change (text on blur or Enter); lists save the whole list a
// moment after the last edit; images upload as soon as they are picked, then
// save like any other value. The server validates everything and answers with
// the stored value and whether it now differs from the original.
//
// A list with an unfinished entry (a required field still empty) waits until
// it is finished instead of failing. Each row has at most one save in flight;
// an edit made meanwhile is sent when it returns, so saves never land out of
// order. In draft mode the same saves go to the draft (see api/index.py).

(function () {
    const root = document.getElementById('siteEditor');
    if (!root) return;

    const status = document.getElementById('saveStatus');
    const listTimers = new Map();
    const busy = new Set();
    let inFlight = 0;
    let failed = false;
    let leaving = false;

    // --- Status and toasts ----------------------------------------------------------

    // The page-wide line reacts when a save lands or fails; typing and "Saving…" stay still.
    function bump(before) {
        const state = status.dataset.state;
        if (!before || before === state || window.prefersReducedMotion?.()) return;
        if (state === 'saved') {
            status.animate([{ scale: 1.15 }, { scale: 1 }], { duration: 280, easing: 'cubic-bezier(0.34, 1.4, 0.64, 1)' });
        } else if (state === 'error') {
            status.animate(['0 0', '-5px 0', '5px 0', '-3px 0', '0 0'].map(translate => ({ translate })), { duration: 360 });
        }
    }

    function setStatus() {
        const before = status.dataset.state;
        if (inFlight > 0) {
            status.textContent = 'Saving…';
            status.dataset.state = 'saving';
        } else if (root.querySelector('.list-row.is-incomplete')) {
            status.textContent = 'Finish the marked entry to save it';
            status.dataset.state = 'waiting';
        } else if (failed) {
            status.textContent = 'Some changes did not save';
            status.dataset.state = 'error';
        } else {
            status.textContent = 'All changes saved';
            status.dataset.state = 'saved';
        }
        bump(before);
    }

    function toast(message, category = 'info') {
        const stack = document.getElementById('toast-stack');
        const node = document.createElement('div');
        node.className = `status-msg ${category}`;
        const text = document.createElement('span');
        text.textContent = message;
        node.append(text);
        stack.append(node);
        setTimeout(() => {
            node.classList.add('is-leaving');
            node.addEventListener('animationend', () => node.remove(), { once: true });
        }, category === 'error' ? 8000 : 4000);
    }

    function mark(node, state) {
        node.classList.remove('is-saving', 'is-saved', 'is-error');
        if (state) node.classList.add(`is-${state}`);
    }

    async function send(url, options) {
        let response;
        try {
            // A fuse committed as the page closes must outlive it (fuse.js).
            const keepalive = leaving || Boolean(window.Fuse?.leaving);
            response = await fetch(url, Object.assign({ credentials: 'same-origin', keepalive }, options));
        } catch (err) {
            throw new Error('Could not reach the server. Check your connection.');
        }
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.error || `Save failed (${response.status}).`);
        return data;
    }

    const post = (url, body) => send(url, { method: 'POST', headers: jsonHeaders(), body: JSON.stringify(body) });

    function track(node, promise) {
        inFlight++;
        failed = false;
        mark(node, 'saving');
        setStatus();
        return promise
            .then(data => {
                mark(node, 'saved');
                return data;
            })
            .catch(err => {
                failed = true;
                mark(node, 'error');
                toast(err.message, 'error');
                throw err;
            })
            .finally(() => {
                inFlight--;
                setStatus();
            });
    }

    // --- Reading a row's value --------------------------------------------------------

    function scalarValue(row) {
        const kind = row.dataset.kind;
        if (kind === 'days') {
            return Array.from(row.querySelectorAll('[data-day]:checked')).map(box => Number(box.value));
        }
        if (kind === 'image') {
            return JSON.parse(row.querySelector('.site-image').dataset.image || 'null');
        }
        const radio = row.querySelector('input[type="radio"][data-value]:checked');
        if (radio) return radio.value;
        const input = row.querySelector('[data-value]');
        if (!input) return null;
        return itemValue(input);
    }

    function itemValue(control) {
        if (control.classList.contains('site-image')) return JSON.parse(control.dataset.image || 'null');
        if (control.type === 'checkbox') return control.checked;
        if (control.type === 'number') return control.value === '' ? null : Number(control.value);
        return control.value;
    }

    function listValue(row) {
        return Array.from(row.querySelectorAll('[data-row]')).map(item => {
            const out = {};
            item.querySelectorAll('[data-item]').forEach(control => {
                out[control.dataset.item] = itemValue(control);
            });
            return out;
        });
    }

    function afterSave(row, data) {
        row.querySelector('.custom-chip').hidden = !data.custom;
        const reset = row.querySelector('.reset-btn');
        reset.hidden = !data.custom || 'locked' in reset.dataset;
        const chip = row.querySelector('.draft-chip');
        if (chip && 'drafted' in data) chip.hidden = !data.drafted;
        if ('draft_count' in data) showDraftCount(data.draft_count);
        row.dataset.saved = JSON.stringify(data.value);
        if (row.dataset.kind === 'list') refreshCards(row);
        if (data.warning) toast(data.warning, 'warning');
        root.dispatchEvent(new CustomEvent('site:saved'));
    }

    // Puts a value the server sent back into a row's controls. Lists, photos and days
    // are simplest to redraw from the server, so those reload the page at this section.
    function applyValue(row, data) {
        const kind = row.dataset.kind;
        if (kind === 'list' || kind === 'image' || kind === 'days') {
            location.hash = row.closest('.settings-section').id;
            location.reload();
            return false;
        }
        const radio = row.querySelector(`input[type="radio"][value="${CSS.escape(String(data.value))}"]`);
        if (radio) radio.checked = true;
        const input = row.querySelector('[data-value]:not([type="radio"])');
        if (input && input.type === 'checkbox') input.checked = Boolean(data.value);
        else if (input) input.value = data.value ?? '';
        afterSave(row, data);
        return true;
    }

    // An entry is unfinished while any field marked * is empty. It is outlined and
    // the list is not sent: the server would only refuse it.
    function cellEmpty(cell) {
        const image = cell.querySelector('.site-image');
        if (image) return JSON.parse(image.dataset.image || 'null') === null;
        const control = cell.querySelector('[data-item]');
        return !control || String(itemValue(control) ?? '').trim() === '';
    }

    function listComplete(row) {
        let complete = true;
        row.querySelectorAll('[data-row]').forEach(item => {
            const unfinished = Array.from(item.querySelectorAll('[data-required]')).some(cellEmpty);
            item.classList.toggle('is-incomplete', unfinished);
            const note = item.querySelector('[data-incomplete-note]');
            if (note) note.hidden = !unfinished;
            if (unfinished) complete = false;
        });
        setStatus();
        return complete;
    }

    // The element that shows the saving/saved/error state for a row.
    function target(row) {
        return row.querySelector('.segmented, .day-picker, .list-editor, .site-image, .switch, [data-value]') || row;
    }

    function save(row) {
        if (row.dataset.kind === 'list') {
            // A photo still uploading has no stored image yet; its upload saves the list when done.
            if (row.querySelector('.site-image.is-saving')) return;
            if (!listComplete(row)) return;
        }
        if (busy.has(row)) {
            row.dataset.pending = '';
            return;
        }
        const value = row.dataset.kind === 'list' ? listValue(row) : scalarValue(row);
        if (JSON.stringify(value) === row.dataset.saved) return;
        busy.add(row);
        track(target(row), post('/admin/api/site', { key: row.dataset.key, value }))
            .then(data => afterSave(row, data))
            .catch(() => {})
            .finally(() => {
                busy.delete(row);
                if ('pending' in row.dataset) {
                    delete row.dataset.pending;
                    save(row);
                }
            });
    }

    function scheduleList(row, delay = 900) {
        clearTimeout(listTimers.get(row));
        listTimers.set(row, setTimeout(() => {
            listTimers.delete(row);
            save(row);
        }, delay));
    }

    // Remember what the page loaded with, so unchanged fields are never re-sent.
    root.querySelectorAll('.setting-row').forEach(row => {
        row.dataset.saved = JSON.stringify(row.dataset.kind === 'list' ? listValue(row) : scalarValue(row));
    });

    // --- Editing ----------------------------------------------------------------------

    root.addEventListener('change', e => {
        const row = e.target.closest('.setting-row');
        if (!row || e.target.matches('[data-image-input]')) return;
        if (e.target.matches('[data-icon-select]')) {
            const preview = e.target.parentElement.querySelector('.icon-preview');
            if (preview) {
                const fresh = document.createElement('i');
                fresh.className = 'icon-preview';
                fresh.setAttribute('data-lucide', e.target.value);
                fresh.setAttribute('aria-hidden', 'true');
                preview.replaceWith(fresh);
                refreshLucideIcons();
            }
        }
        if (e.target.type === 'checkbox' && e.target.closest('.switch')) {
            const text = e.target.closest('.switch').querySelector('[data-switch-text]');
            if (text) text.textContent = e.target.checked ? 'On' : 'Off';
        }
        if (row.dataset.kind === 'list') scheduleList(row, 300);
        else save(row);
    });

    root.addEventListener('input', e => {
        if (e.target.type === 'file' || e.target.id === 'settingsSearch') return;
        const counter = e.target.closest('.text-with-count')?.querySelector('.char-count');
        if (counter) counter.textContent = `${e.target.value.length} / ${e.target.maxLength}`;
        const row = e.target.closest('.setting-row');
        if (row?.dataset.kind === 'list') scheduleList(row);
        const clear = row?.querySelector('[data-action="clear-value"]');
        if (clear) clear.hidden = !e.target.value;
    });

    root.addEventListener('keydown', e => {
        if (e.key !== 'Enter' || !e.target.matches('input[type="text"], input[type="url"], input[type="email"]')) return;
        e.preventDefault();
        e.target.blur();
    });

    // --- Lists: add, remove, reorder --------------------------------------------------

    function refreshListButtons(row) {
        const list = row.querySelector('[data-list]');
        const rows = Array.from(list.querySelectorAll('[data-row]'));
        rows.forEach((item, i) => {
            item.querySelector('[data-action="row-up"]').disabled = i === 0;
            item.querySelector('[data-action="row-down"]').disabled = i === rows.length - 1;
        });
        row.querySelector('[data-action="row-add"]').disabled = rows.length >= Number(list.dataset.max);
    }

    function addRow(row) {
        const item = row.querySelector('[data-row-template]').content.firstElementChild.cloneNode(true);
        row.querySelector('[data-list]').append(item);
        refreshLucideIcons();
        refreshListButtons(row);
        return item;
    }


    // --- Lists shown as cards ---------------------------------------------------------
    // A long entry (a fundraiser, an alumnus) is a one-line card; its fields open in a
    // dialog. The card is redrawn from the fields, so it always matches what is saved.

    const money = n => `$${Number(n).toLocaleString()}`;

    function cellValue(item, key) {
        const control = item.querySelector(`[data-item="${key}"]`);
        return control ? itemValue(control) : null;
    }

    function shortDate(value) {
        if (!value) return '';
        const date = new Date(value.length === 10 ? `${value}T12:00` : value);
        if (Number.isNaN(date.getTime())) return '';
        return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
    }

    function refreshCard(item) {
        if (!item.classList.contains('list-row--card')) return;
        const title = item.querySelector('[data-card-title]');
        const name = item.querySelector('.list-cell--text [data-item]');
        title.textContent = (name && name.value.trim()) || 'Untitled entry';
        title.classList.toggle('is-empty', !(name && name.value.trim()));

        const meta = [];
        const when = shortDate(cellValue(item, 'starts') || cellValue(item, 'date'));
        if (when) meta.push(when);
        const year = cellValue(item, 'class_year');
        if (year) meta.push(`Class of ${year}`);
        const raised = cellValue(item, 'raised');
        const goal = cellValue(item, 'goal');
        if (raised !== null && raised !== undefined) meta.push(`${money(raised)} raised${goal ? ` of ${money(goal)}` : ''}`);
        else if (goal) meta.push(`Goal ${money(goal)}`);
        const place = cellValue(item, 'location') || cellValue(item, 'school');
        if (place) meta.push(place);
        if (!meta.length) {
            const text = item.querySelector('.list-cell--textarea [data-item]');
            if (text && text.value.trim()) meta.push(text.value.trim().slice(0, 90) + (text.value.trim().length > 90 ? '…' : ''));
        }
        item.querySelector('[data-card-meta]').textContent = meta.join(' · ');

        const chips = item.querySelector('[data-card-chips]');
        chips.replaceChildren();
        const chip = (text, tone) => {
            const span = document.createElement('span');
            span.className = `list-card-chip list-card-chip--${tone}`;
            span.textContent = text;
            chips.append(span);
        };
        if (item.classList.contains('is-incomplete')) chip('Unfinished', 'warn');
        if (cellValue(item, 'hidden') === true) chip('Draft', 'muted');
        if (cellValue(item, 'featured') === true) chip('Pinned', 'gold');
        if (cellValue(item, 'mentor') === true) chip('Mentor', 'gold');

        const preview = item.querySelector('.site-image-preview');
        const img = item.querySelector('[data-card-img]');
        const src = preview && !preview.hidden ? preview.getAttribute('src') : '';
        img.hidden = !src;
        if (src) img.src = src;
        else img.removeAttribute('src');
        item.querySelector('.list-card-thumb').classList.toggle('has-photo', Boolean(src));

        const heading = item.querySelector('[data-dialog-title]');
        if (heading) heading.textContent = title.classList.contains('is-empty') ? 'New entry' : title.textContent;
    }

    function refreshCards(row) {
        row.querySelectorAll('.list-row--card').forEach(refreshCard);
    }

    function openEntry(item) {
        const dialog = item.querySelector('.list-dialog');
        if (!dialog || dialog.open) return;
        dialog.showModal();
        const first = dialog.querySelector('.list-dialog-body input:not([type="file"]), .list-dialog-body textarea, .list-dialog-body select');
        if (first) first.focus();
    }

    function entryEmpty(item) {
        return Array.from(item.querySelectorAll('[data-item]')).every(control => {
            const value = itemValue(control);
            return value === null || value === false || String(value).trim() === '';
        });
    }

    root.querySelectorAll('.list-dialog').forEach(watchDialog);

    function watchDialog(dialog) {
        const item = dialog.closest('[data-row]');
        // Escape first closes an open dropdown or date picker inside, not the whole dialog.
        dialog.addEventListener('cancel', e => {
            if (dialog.querySelector('.ctl-pop:not(.is-leaving)')) e.preventDefault();
        });
        // A click on the dimmed backdrop lands on the dialog itself.
        dialog.addEventListener('click', e => {
            if (e.target === dialog) dialog.close();
        });
        dialog.addEventListener('close', () => {
            const row = item.closest('.setting-row');
            if (!row) return;
            // A new entry closed before anything was typed is dropped, not left behind.
            if (entryEmpty(item)) {
                item.remove();
                refreshListButtons(row);
                listComplete(row);
                scheduleList(row, 100);
                // Its card is gone, so focus goes back to the button that made it.
                row.querySelector('[data-action="row-add"]')?.focus({ preventScroll: true });
                return;
            }
            refreshCard(item);
            scheduleList(row, 0);
        });
    }

    root.querySelectorAll('.setting-row[data-kind="list"]').forEach(row => {
        listComplete(row);
        refreshCards(row);
    });

    root.addEventListener('input', e => {
        const item = e.target.closest('.list-row--card');
        if (item) refreshCard(item);
    });
    root.addEventListener('change', e => {
        const item = e.target.closest('.list-row--card');
        if (item) refreshCard(item);
    });

    root.addEventListener('click', e => {
        const button = e.target.closest('[data-action]');
        if (!button) return;
        const row = button.closest('.setting-row');
        const action = button.dataset.action;

        if (action === 'row-add') {
            const item = addRow(row);
            // The new row drops into the list.
            if (!item.classList.contains('list-row--card') && !window.prefersReducedMotion?.()) {
                item.animate([{ translate: '0 -10px', opacity: 0 }, { translate: '0 0', opacity: 1 }],
                    { duration: 240, easing: 'cubic-bezier(0.25, 1, 0.5, 1)' });
            }
            // Saved once something is typed; an empty new row would fail validation.
            if (item.classList.contains('list-row--card')) {
                watchDialog(item.querySelector('.list-dialog'));
                refreshCard(item);
                openEntry(item);
            } else {
                item.querySelector('input:not([type="file"]), textarea, select')?.focus();
            }
        } else if (action === 'row-open') {
            openEntry(button.closest('[data-row]'));
        } else if (action === 'row-close') {
            button.closest('dialog').close();
        } else if (action === 'row-remove') {
            Fuse.arm(button, {
                label: 'Removing this entry',
                run: () => {
                    button.closest('[data-row]').remove();
                    refreshListButtons(row);
                    // Leaving the page: save now, a timer would never fire.
                    if (Fuse.leaving) save(row);
                    else scheduleList(row, 100);
                },
            });
        } else if (action === 'row-up' || action === 'row-down') {
            const item = button.closest('[data-row]');
            const sibling = action === 'row-up' ? item.previousElementSibling : item.nextElementSibling;
            if (!sibling) return;
            if (action === 'row-up') sibling.before(item);
            else sibling.after(item);
            refreshListButtons(row);
            button.focus();
            scheduleList(row, 300);
        } else if (action === 'reset') {
            Fuse.arm(button, { label: 'Putting back the original', run: () => resetRow(row) });
        } else if (action === 'history') {
            toggleHistory(row, button);
        } else if (action === 'history-restore') {
            restore(row, button);
        } else if (action === 'draft-publish') {
            publishDraft(button);
        } else if (action === 'draft-discard') {
            Fuse.arm(button, {
                label: 'Throwing away the draft',
                detail: 'The published site stays as it is',
                run: () => post('/admin/api/site/draft', { action: 'discard' })
                    .then(() => location.reload())
                    .catch(err => toast(err.message, 'error')),
            });
        } else if (action === 'clear-value') {
            Fuse.arm(button, {
                label: 'Clearing this field',
                run: () => {
                    row.querySelector('[data-value]').value = '';
                    button.hidden = true;
                    save(row);
                },
            });
        } else if (action === 'clear-image') {
            Fuse.arm(button, {
                label: 'Removing this image',
                run: () => {
                    setImage(row.querySelector('.site-image'), null);
                    save(row);
                },
            });
        }
    });

    function resetRow(row) {
        track(target(row), post('/admin/api/site/reset', { key: row.dataset.key }))
            .then(data => {
                if (applyValue(row, data)) toast('Put back to the original.', 'success');
            })
            .catch(() => {});
    }

    // --- Earlier versions ----------------------------------------------------------------

    let openHistory = null;

    function closeHistory() {
        if (!openHistory) return;
        openHistory.pop.remove();
        openHistory.button.setAttribute('aria-expanded', 'false');
        openHistory = null;
    }

    function historyItem(item, index) {
        const li = document.createElement('li');
        const text = document.createElement('div');
        text.className = 'history-text';
        const preview = document.createElement('span');
        preview.className = 'history-preview';
        preview.textContent = item.original ? `Original: ${item.preview}` : item.preview;
        const meta = document.createElement('small');
        meta.textContent = `Until ${item.at}` + (item.by ? ` · changed by ${item.by}` : '');
        text.append(preview, meta);
        const restoreBtn = document.createElement('button');
        restoreBtn.type = 'button';
        restoreBtn.className = 'admin-btn admin-btn-secondary admin-btn-small';
        restoreBtn.dataset.action = 'history-restore';
        restoreBtn.dataset.index = String(index);
        restoreBtn.textContent = 'Use this';
        li.append(text, restoreBtn);
        return li;
    }

    async function toggleHistory(row, button) {
        const wasOpen = openHistory?.button === button;
        closeHistory();
        if (wasOpen) return;
        const pop = document.createElement('div');
        pop.className = 'history-pop';
        pop.setAttribute('role', 'dialog');
        pop.setAttribute('aria-label', button.getAttribute('aria-label'));
        pop.innerHTML = '<p class="history-empty">Loading…</p>';
        button.after(pop);
        button.setAttribute('aria-expanded', 'true');
        openHistory = { pop, button, items: [] };
        let items;
        try {
            items = (await send(`/admin/api/site/history?key=${encodeURIComponent(row.dataset.key)}`)).items;
        } catch (err) {
            pop.querySelector('.history-empty').textContent = err.message;
            return;
        }
        if (openHistory?.pop !== pop) return;
        openHistory.items = items;
        pop.replaceChildren();
        if (!items.length) {
            const empty = document.createElement('p');
            empty.className = 'history-empty';
            empty.textContent = 'No earlier versions yet. Each change you make from now on is kept here.';
            pop.append(empty);
            return;
        }
        const list = document.createElement('ol');
        items.forEach((item, i) => list.append(historyItem(item, i)));
        pop.append(list);
        list.querySelector('button')?.focus();
    }

    function restore(row, button) {
        const item = openHistory?.items[Number(button.dataset.index)];
        if (!item) return;
        closeHistory();
        clearTimeout(listTimers.get(row));
        listTimers.delete(row);
        track(target(row), post('/admin/api/site', { key: row.dataset.key, value: item.value }))
            .then(data => {
                if (applyValue(row, data)) toast('Earlier version put back.', 'success');
            })
            .catch(() => {});
    }

    document.addEventListener('click', e => {
        if (openHistory && !openHistory.pop.contains(e.target) && !openHistory.button.contains(e.target)) closeHistory();
    });
    document.addEventListener('keydown', e => {
        if (e.key !== 'Escape' || !openHistory) return;
        const { button } = openHistory;
        closeHistory();
        button.focus();
    });

    // --- Draft mode ------------------------------------------------------------------------

    function showDraftCount(count) {
        root.querySelectorAll('[data-draft-count]').forEach(node => { node.textContent = String(count); });
        root.querySelectorAll('[data-action="draft-publish"], [data-action="draft-discard"]').forEach(node => {
            node.disabled = count === 0;
        });
    }

    function publishDraft(button) {
        button.disabled = true;
        post('/admin/api/site/draft', { action: 'publish' })
            .then(data => {
                toast(`Published ${data.published} change${data.published === 1 ? '' : 's'}.`, 'success');
                setTimeout(() => location.reload(), 600);
            })
            .catch(err => {
                button.disabled = false;
                toast(err.message, 'error');
            });
    }

    root.querySelector('[data-draft-toggle]')?.addEventListener('change', e => {
        const toggle = e.target;
        toggle.disabled = true;
        post('/admin/api/site/draft', { action: toggle.checked ? 'on' : 'off' })
            .then(() => location.reload())
            .catch(err => {
                toggle.checked = !toggle.checked;
                toggle.disabled = false;
                toast(err.message, 'error');
            });
    });

    // --- Images ---------------------------------------------------------------------------

    // Big photos are shrunk in the browser before upload: production has no image
    // library, and phone photos are often 4000px wide.
    const MAX_SIDE = 2000;

    function loadImage(file) {
        return new Promise((resolve, reject) => {
            const img = new Image();
            img.onload = () => resolve(img);
            img.onerror = () => reject(new Error('That file could not be read as an image.'));
            img.src = URL.createObjectURL(file);
        });
    }

    async function prepare(file) {
        const img = await loadImage(file);
        let { naturalWidth: width, naturalHeight: height } = img;
        const scale = Math.min(1, MAX_SIDE / Math.max(width, height));
        if (scale === 1 && file.size < 1.5 * 1024 * 1024) return { blob: file, name: file.name, width, height };
        width = Math.round(width * scale);
        height = Math.round(height * scale);
        const canvas = document.createElement('canvas');
        canvas.width = width;
        canvas.height = height;
        canvas.getContext('2d').drawImage(img, 0, 0, width, height);
        const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/webp', 0.85));
        if (!blob || blob.type !== 'image/webp') {
            const jpeg = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.85));
            return { blob: jpeg, name: 'photo.jpg', width, height };
        }
        return { blob, name: 'photo.webp', width, height };
    }

    function setImage(holder, image, localUrl) {
        const preview = holder.querySelector('.site-image-preview');
        const label = holder.querySelector('[data-image-label]');
        if (image || localUrl) {
            preview.src = localUrl || image.src;
            preview.hidden = false;
            label.textContent = 'Replace';
        } else {
            preview.hidden = true;
            preview.removeAttribute('src');
            label.textContent = 'Drop a photo or browse';
        }
        holder.dataset.image = JSON.stringify(image || null);
        const clear = holder.querySelector('[data-action="clear-image"]');
        if (clear) clear.hidden = !image;
    }

    async function upload(holder, file) {
        if (!file) return;
        const row = holder.closest('.setting-row');
        let prepared;
        try {
            prepared = await prepare(file);
        } catch (err) {
            toast(err.message, 'error');
            return;
        }
        const form = new FormData();
        form.append('file', prepared.blob, prepared.name);
        form.append('width', String(prepared.width));
        form.append('height', String(prepared.height));
        setImage(holder, null, URL.createObjectURL(prepared.blob));
        track(holder, send('/admin/api/site/image', { method: 'POST', headers: { 'X-CSRF-Token': csrfToken() }, body: form }))
            .then(data => {
                setImage(holder, data.image);
                holder.closest('[data-row]')?.removeAttribute('data-fresh');
                if (row.dataset.kind === 'list') scheduleList(row, 100);
                else save(row);
            })
            .catch(() => {
                // A photo added by dropping several at once goes again if it could not be stored.
                const item = holder.closest('[data-row][data-fresh]');
                if (!item) {
                    setImage(holder, null);
                    return;
                }
                item.remove();
                refreshListButtons(row);
                scheduleList(row, 100);
            });
    }

    // Dropped and pasted files arrive as a change on the input too (controls.js puts them there).
    root.addEventListener('change', e => {
        if (e.target.matches('[data-image-input]')) upload(e.target.closest('.site-image'), e.target.files[0]);
    });

    // A description from the file name ("robot-at-worlds.jpg" is "Robot at worlds"). Camera
    // names like IMG_2041 say nothing, so those get a plain one to change.
    function describeFile(file) {
        const words = file.name.replace(/\.[^.]+$/, '').replace(/[_\-.]+/g, ' ').replace(/\s+/g, ' ').trim();
        const meaningful = words.replace(/\b(img|dsc|dscn|pxl|mvimg|photo|image|screenshot|screen shot|whatsapp image)\b/gi, '')
            .replace(/[\d\s]+/g, '');
        if (meaningful.length < 3) return 'Team photo';
        return (words.charAt(0).toUpperCase() + words.slice(1)).slice(0, 150);
    }

    // Photos dropped on a photo list, rather than on one of its photos, become new entries.
    root.addEventListener('ctl:files', e => {
        const row = e.target;
        if (!row.matches('.setting-row[data-kind="list"]')) return;
        e.preventDefault();
        const list = row.querySelector('[data-list]');
        const max = Number(list.dataset.max);
        const room = Math.max(0, max - list.querySelectorAll('[data-row]').length);
        const files = e.detail.files.slice(0, room);
        if (!files.length) {
            toast(`This list is full (${max} photos). Remove one to make room.`, 'error');
            return;
        }
        const added = files.map(file => {
            const item = addRow(row);
            item.dataset.fresh = '';
            const alt = item.querySelector('[data-item="alt"]');
            if (alt) alt.value = describeFile(file);
            upload(item.querySelector('.site-image'), file);
            return item;
        });
        added[0].scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        const left = e.detail.files.length - files.length;
        toast(`Adding ${files.length} photo${files.length === 1 ? '' : 's'}. Check each description.`
            + (left ? ` ${left} did not fit: the most is ${max}.` : ''), left ? 'error' : 'success');
    });

    // --- Pages, one at a time ----------------------------------------------------------
    //
    // Site settings holds some two hundred settings, so it shows one page at a time: the
    // side menu (or #page in the address) picks it. #section.field opens the page that
    // holds that setting and points at it, which is where search results (Ctrl+K) land.
    // Typing in "Find a setting", or "Changed only", looks across every page at once. The
    // one-section editor (fundraisers) has no menu and shows it all.

    const sections = Array.from(root.querySelectorAll('.settings-section'));
    const navLinks = Array.from(root.querySelectorAll('.settings-nav a'));
    const paged = navLinks.length > 0;
    const search = document.getElementById('settingsSearch');
    const searchEmpty = root.querySelector('[data-search-empty]');
    const changedToggle = root.querySelector('[data-only-changed]');
    let current = sections[0] || null;

    const onlyChanged = () => changedToggle?.getAttribute('aria-pressed') === 'true';

    // --- Settings behind a switch -------------------------------------------------------
    // A "Show ..." switch that is off tucks away the settings under it (data-needs names the
    // switch), with a note saying how many there are and a way to see them anyway. Search
    // and "Changed only" still find them.
    const revealed = new Set();

    function switchRow(key) {
        return root.querySelector(`.setting-row[data-key="${CSS.escape(key)}"]`);
    }

    function switchOn(key) {
        const box = switchRow(key)?.querySelector('input[type="checkbox"][data-value]');
        return !box || box.checked;
    }

    function tucked(row) {
        const key = row.dataset.needs;
        return Boolean(key) && !switchOn(key) && !revealed.has(key);
    }

    function refreshNeedsNotes() {
        const counts = new Map();
        root.querySelectorAll('.setting-row[data-needs]').forEach(row => {
            counts.set(row.dataset.needs, (counts.get(row.dataset.needs) || 0) + 1);
        });
        counts.forEach((count, key) => {
            const row = switchRow(key);
            if (!row) return;
            let note = row.querySelector('[data-needs-note]');
            if (!note) {
                note = document.createElement('p');
                note.className = 'needs-note';
                note.dataset.needsNote = '';
                const text = document.createElement('span');
                const show = document.createElement('button');
                show.type = 'button';
                show.className = 'needs-show';
                show.textContent = 'Show them anyway';
                show.addEventListener('click', () => {
                    revealed.add(key);
                    applyView();
                });
                note.append(text, show);
                row.querySelector('.setting-label').append(note);
            }
            note.firstChild.textContent = `${count} more setting${count === 1 ? "" : "s"} appear${count === 1 ? "s" : ""} when this is on. `;
            note.hidden = switchOn(key) || revealed.has(key);
        });
    }

    root.addEventListener('change', e => {
        if (e.target.matches('.setting-row input[type="checkbox"][data-value]')) applyView();
    });


    // What a row is found by: its section, group, label and hint, and the text it holds now,
    // so a setting can be found by the words it puts on the page.
    function rowText(row, sectionTitle, groupTitle) {
        if (!row.dataset.search) {
            // The placeholder help lists the same words on many rows, so it is left out.
            const label = (row.querySelector('.setting-label') || row).cloneNode(true);
            label.querySelector('.token-help')?.remove();
            row.dataset.search = [sectionTitle, groupTitle, label.textContent].join(' ').replace(/\s+/g, ' ').toLowerCase();
        }
        const typed = Array.from(row.querySelectorAll('input[type="text"], input[type="url"], input[type="email"], textarea'),
            control => control.value).join(' ').toLowerCase();
        return `${row.dataset.search} ${typed}`;
    }

    function applyView() {
        const words = (search?.value || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
        const changedOnly = onlyChanged();
        const filtering = words.length > 0 || changedOnly;
        let any = false;
        const matches = (row, sectionTitle, groupTitle) => !filtering || (
            (!changedOnly || row.querySelector('.custom-chip:not([hidden]), .draft-chip:not([hidden])'))
            && (!words.length || words.every(word => rowText(row, sectionTitle, groupTitle).includes(word))));
        sections.forEach(section => {
            const sectionTitle = section.querySelector('h2').textContent;
            let shown = 0;
            let title = null;
            let titleShown = false;
            // A page of Site settings: its blocks, each hidden when none of its rows show.
            section.querySelectorAll('.page-block').forEach(block => {
                const blockTitle = block.querySelector('.settings-group-title').textContent;
                let inBlock = 0;
                block.querySelectorAll('.setting-row').forEach(row => {
                    row.hidden = !matches(row, sectionTitle, blockTitle) || (!filtering && tucked(row));
                    if (!row.hidden) inBlock++;
                });
                block.hidden = inBlock === 0;
                shown += inBlock;
            });
            const blockLinks = section.querySelector('.page-blocks');
            if (blockLinks) blockLinks.hidden = filtering;
            // A one-section editor: group titles between its rows.
            Array.from(section.children).forEach(node => {
                if (node.matches('.settings-group-title')) {
                    if (title) title.hidden = !titleShown;
                    title = node;
                    titleShown = false;
                } else if (node.matches('.setting-row')) {
                    node.hidden = !matches(node, sectionTitle, title?.textContent || '') || (!filtering && tucked(node));
                    if (!node.hidden) {
                        shown++;
                        titleShown = true;
                    }
                }
            });
            if (title) title.hidden = !titleShown;
            section.hidden = filtering ? shown === 0 : paged && section !== current;
            const link = navLinks.find(a => a.getAttribute('href') === `#${section.id}`);
            if (link) {
                const isCurrent = !filtering && section === current;
                link.classList.toggle('is-empty', filtering && shown === 0);
                link.classList.toggle('is-current', isCurrent);
                if (isCurrent) link.setAttribute('aria-current', 'true');
                else link.removeAttribute('aria-current');
            }
            if (shown) any = true;
        });
        root.classList.toggle('is-filtering', filtering);
        refreshNeedsNotes();
        if (searchEmpty) {
            searchEmpty.hidden = any;
            searchEmpty.textContent = changedOnly && !words.length
                ? 'Nothing has been changed from the original.' : 'No setting matches.';
        }
    }

    function clearFilters() {
        if (search) search.value = '';
        changedToggle?.setAttribute('aria-pressed', 'false');
    }

    function point(row) {
        row.scrollIntoView({ block: 'center' });
        row.classList.remove('is-found');
        // Restart the highlight if the same setting is opened twice.
        void row.offsetWidth;
        row.classList.add('is-found');
        setTimeout(() => row.classList.remove('is-found'), 3200);
        row.querySelector('input:not([type="file"]):not([type="hidden"]), textarea, select, button')?.focus({ preventScroll: true });
    }

    // Show what the address asks for. `moved` is true when the visitor picked something
    // (a menu link, a search result), so the page should bring it into view.
    function route(moved) {
        const key = decodeURIComponent(location.hash.replace('#', ''));
        // #page, #section.field, or (older links) #section: the page that holds that
        // setting, or the first page holding any of the section's settings.
        const row = key.includes('.') ? root.querySelector(`.setting-row[data-key="${CSS.escape(key)}"]`) : null;
        const section = row?.closest('.settings-section') || sections.find(s => s.id === key)
            || root.querySelector(`.setting-row[data-key^="${CSS.escape(key)}."]`)?.closest('.settings-section');
        if (!paged) {
            if (row) point(row);
            return;
        }
        if (section) {
            current = section;
            clearFilters();
        }
        // A link straight to a tucked-away setting shows it.
        if (row?.dataset.needs) revealed.add(row.dataset.needs);
        applyView();
        root.querySelector('.settings-layout').classList.add('is-ready');
        navLinks.find(a => a.classList.contains('is-current'))?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
        showPreview(current);
        if (row) point(row);
        else if (section && moved) {
            const top = root.querySelector('.settings-layout').getBoundingClientRect().top + window.scrollY - 96;
            if (window.scrollY > top) window.scrollTo({ top });
        }
    }

    // With no address the editor opens on "Start here" (the first section).
    window.addEventListener('hashchange', () => route(true));
    // script.js smooth-scrolls in-page links without changing the address, and here the
    // address is what picks the section, so the menu and pager links set it themselves.
    root.addEventListener('click', e => {
        // The strip of block names at the top of a page jumps to that block.
        const jump = e.target.closest('[data-block-link]');
        if (jump) {
            e.preventDefault();
            const block = document.getElementById(jump.getAttribute('href').slice(1));
            block?.scrollIntoView({ block: 'start', behavior: calm() ? 'auto' : 'smooth' });
            if (block) lookAt(block);
            return;
        }
        const link = e.target.closest('.settings-nav a, .settings-pager a, .settings-start a');
        if (!link || !paged) return;
        e.preventDefault();
        const hash = link.getAttribute('href');
        // The same link twice changes no address: show the section again by hand.
        if (hash === location.hash) route(true);
        else location.hash = hash;
    });

    search?.addEventListener('input', applyView);
    search?.addEventListener('keydown', e => {
        if (e.key === 'Escape' && search.value) {
            search.value = '';
            applyView();
        }
    });
    changedToggle?.addEventListener('click', () => {
        changedToggle.setAttribute('aria-pressed', String(!onlyChanged()));
        applyView();
    });
    // "/" jumps to "Find a setting", as it opens the search on the dashboard.
    document.addEventListener('keydown', e => {
        if (e.key !== '/' || !search || e.ctrlKey || e.metaKey || e.altKey
            || e.target.matches('input, textarea, select, [contenteditable]')) return;
        e.preventDefault();
        search.focus();
    });

    // --- The preview -----------------------------------------------------------------------
    //
    // Pages with a preview show the real page in a frame beside their settings (the
    // server lets an admin's ?preview=1 be framed by this site). The frame is drawn at
    // the chosen width and shrunk to fit. Focusing a block scrolls the preview to that
    // part of the page; every save reloads it where it was.

    const pane = root.querySelector('[data-preview-pane]');
    const frame = pane?.querySelector('[data-preview-frame]');
    const stage = pane?.querySelector('[data-preview-stage]');
    const layout = root.querySelector('.settings-layout');
    const wide = window.matchMedia('(min-width: 1180px)');
    const SIZE_KEY = 'siteSettingsPreviewWidth';
    let previewWidth = Number(localStorage.getItem(SIZE_KEY)) || 1280;
    let lastFind = null;
    let keepScroll = null;
    let reloadTimer = null;

    function calm() {
        return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    }

    function fit() {
        if (!frame || pane.hidden) return;
        const scale = Math.min(1, stage.clientWidth / previewWidth);
        frame.style.width = `${previewWidth}px`;
        frame.style.height = `${stage.clientHeight / scale}px`;
        frame.style.transform = `scale(${scale})`;
        pane.querySelectorAll('[data-preview-size]').forEach(button => {
            button.setAttribute('aria-pressed', String(Number(button.dataset.previewSize) === previewWidth));
        });
    }

    function showPreview(section) {
        if (!pane) return;
        const url = wide.matches ? section?.dataset.preview : null;
        pane.hidden = !url;
        layout.classList.toggle('is-previewing', Boolean(url));
        if (!url) return;
        if (frame.dataset.src !== url) {
            frame.dataset.src = url;
            lastFind = null;
            keepScroll = null;
            frame.src = url;
        }
        fit();
    }

    function frameWindow() {
        try {
            return frame?.contentWindow?.document ? frame.contentWindow : null;
        } catch {
            return null;
        }
    }

    function scrollPreview(find, flash) {
        const win = frameWindow();
        if (!win || !find) return;
        const behavior = calm() || !flash ? 'instant' : 'smooth';
        if (find === 'top') {
            win.scrollTo({ top: 0, behavior });
            return;
        }
        const target = win.document.querySelector(find);
        if (!target) return;
        win.scrollTo({ top: target.getBoundingClientRect().top + win.scrollY - 16, behavior });
        if (!flash) return;
        target.classList.remove('is-preview-focus');
        void target.offsetWidth;
        target.classList.add('is-preview-focus');
        setTimeout(() => target.classList.remove('is-preview-focus'), 1600);
    }

    function lookAt(block) {
        const find = block?.dataset.find;
        if (!find || find === lastFind || pane?.hidden) return;
        lastFind = find;
        scrollPreview(find, true);
    }

    if (pane) {
        root.addEventListener('focusin', e => lookAt(e.target.closest?.('.page-block')));
        root.addEventListener('site:saved', () => {
            if (pane.hidden) return;
            clearTimeout(reloadTimer);
            reloadTimer = setTimeout(() => {
                const win = frameWindow();
                keepScroll = win ? win.scrollY : null;
                if (win) win.location.reload();
                else frame.src = frame.dataset.src;
            }, 350);
        });
        frame.addEventListener('load', () => {
            const win = frameWindow();
            if (!win) return;
            win.document.documentElement.classList.add('is-site-preview');
            if (keepScroll !== null) win.scrollTo({ top: keepScroll, behavior: 'instant' });
            else if (lastFind) scrollPreview(lastFind, false);
            keepScroll = null;
        });
        pane.addEventListener('click', e => {
            const size = e.target.closest('[data-preview-size]');
            if (size) {
                previewWidth = Number(size.dataset.previewSize);
                localStorage.setItem(SIZE_KEY, String(previewWidth));
                fit();
                // The page reflows at the new width: bring the part being edited back.
                if (lastFind) requestAnimationFrame(() => scrollPreview(lastFind, false));
            }
            if (e.target.closest('[data-preview-reload]')) {
                keepScroll = frameWindow()?.scrollY ?? null;
                frame.src = frame.dataset.src;
            }
        });
        new ResizeObserver(fit).observe(stage);
        wide.addEventListener('change', () => showPreview(current));
    }

    route(false);



    root.querySelectorAll('.setting-row[data-kind="list"]').forEach(refreshListButtons);

    // Text saves when its field loses focus; closing the tab does not always do that.
    function focusedUnsaved() {
        const row = document.activeElement?.closest?.('.setting-row');
        if (!row || row.dataset.kind === 'list') return null;
        return JSON.stringify(scalarValue(row)) !== row.dataset.saved ? row : null;
    }

    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState !== 'hidden') return;
        const row = focusedUnsaved();
        if (!row) return;
        leaving = true;
        save(row);
        leaving = false;
    });

    window.addEventListener('beforeunload', e => {
        if (inFlight > 0 || listTimers.size > 0 || focusedUnsaved() || root.querySelector('.list-row.is-incomplete')) {
            e.preventDefault();
            e.returnValue = '';
        }
    });

    setStatus();
})();
