// The team bookshelf (homepage): one book per robot team per season on a shelf that runs
// the width of the page. The books slide slowly from one side to the other and come
// back round, like a conveyor. It stops while the pointer is over it or a book has
// focus, the arrows move it a book at a time, and a book that gets keyboard focus
// slides into view.
//
// The books are copied as many times as it takes to fill the shelf, so the loop never
// shows a gap; the copies are hidden from screen readers and the keyboard.
// With motion reduced (device setting or My Account) it does nothing, and the books
// stay a plain shelf you can scroll along.
(function () {
    'use strict';

    var stage = document.querySelector('[data-shelf]');
    if (!stage) return;

    var reduced = (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches)
        || document.documentElement.getAttribute('data-motion') === 'reduce';
    if (reduced) return;

    var track = stage.querySelector('[data-shelf-ring]');
    var controls = document.querySelector('[data-shelf-controls]');
    var originals = Array.prototype.slice.call(track.children);
    var SPEED = 0.045; // pixels per millisecond: about 45px a second

    stage.classList.add('is-rolling');

    var gap = parseFloat(getComputedStyle(track).columnGap) || 0;
    var bookWidth = originals[0].offsetWidth + gap;
    if (!originals[0].offsetWidth) return;

    // Copies until the shelf is full with a book to spare at each end.
    function fill() {
        while (track.children.length * bookWidth < stage.offsetWidth + bookWidth * 3) {
            originals.forEach(function (book) {
                var copy = book.cloneNode(true);
                copy.setAttribute('aria-hidden', 'true');
                copy.classList.add('is-copy');
                copy.querySelectorAll('a').forEach(function (a) { a.tabIndex = -1; });
                track.appendChild(copy);
            });
        }
    }
    fill();
    if (controls) controls.hidden = false;

    // `offset` is how far the track has slid left. A book that slides off one end is moved
    // round to the other, so the books keep coming like a conveyor.
    var offset = 0;
    var target = null;
    var hovering = false;
    var focused = false;
    var onScreen = true;
    var running = false;
    var last = 0;

    function shift(by) {
        offset += by;
        if (target !== null) target += by;
    }

    function draw() {
        while (offset >= track.firstElementChild.offsetWidth + gap) {
            var first = track.firstElementChild;
            shift(-(first.offsetWidth + gap));
            track.appendChild(first);
        }
        while (offset < 0) {
            var lastBook = track.lastElementChild;
            track.insertBefore(lastBook, track.firstElementChild);
            shift(lastBook.offsetWidth + gap);
        }
        track.style.transform = 'translateX(' + (-offset).toFixed(1) + 'px)';
    }

    function frame(now) {
        var dt = last ? Math.min(now - last, 64) : 0;
        last = now;
        if (target !== null) {
            offset += (target - offset) * Math.min(1, dt / 120);
            if (Math.abs(target - offset) < 0.5) {
                offset = target;
                target = null;
            }
        } else if (!hovering && !focused) {
            offset += dt * SPEED;
        }
        draw();
        if (onScreen && !document.hidden) {
            requestAnimationFrame(frame);
        } else {
            running = false;
        }
    }

    function start() {
        if (running || !onScreen || document.hidden) return;
        running = true;
        last = 0;
        requestAnimationFrame(frame);
    }

    stage.addEventListener('pointerenter', function () { hovering = true; });
    stage.addEventListener('pointerleave', function () { hovering = false; });

    // A focused book slides to the middle of the shelf. The stage never scrolls itself.
    stage.addEventListener('focusin', function (e) {
        focused = true;
        stage.scrollLeft = 0;
        var book = e.target.closest('.shelf-book');
        if (!book) return;
        var box = book.getBoundingClientRect();
        var middle = stage.getBoundingClientRect().left + stage.clientWidth / 2;
        target = offset + (box.left + box.width / 2 - middle);
        start();
    });
    stage.addEventListener('focusout', function (e) {
        if (!stage.contains(e.relatedTarget)) focused = false;
    });

    if (controls) {
        controls.addEventListener('click', function (e) {
            var button = e.target.closest('[data-shelf-turn]');
            if (!button) return;
            var from = target === null ? offset : target;
            target = from + Number(button.getAttribute('data-shelf-turn')) * bookWidth * 2;
            start();
        });
    }

    if ('IntersectionObserver' in window) {
        new IntersectionObserver(function (entries) {
            onScreen = entries[0].isIntersecting;
            start();
        }).observe(stage);
    }
    document.addEventListener('visibilitychange', start);
    window.addEventListener('resize', fill);

    draw();
    start();
})();
