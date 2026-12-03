// ============================================
// MEPHAM ROBOTICS - ENHANCED INTERACTIONS
// ============================================

// --- LUCIDE ICONS ---
// Call after inserting any markup containing [data-lucide] elements.
function refreshLucideIcons() {
    if (window.lucide) {
        lucide.createIcons();
    }
}
document.addEventListener('DOMContentLoaded', refreshLucideIcons);

// --- NAVIGATION TOGGLE ---
// --- CSRF ---
// Every state-changing request has to echo the token the server put in the
// page, so keep one accessor rather than re-reading the meta tag everywhere.
function csrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute('content') : '';
}

function jsonHeaders() {
    return { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken() };
}

function toggleNav(force) {
    const nav = document.getElementById("mySidenav");
    const overlay = document.getElementById("overlay");
    if (!nav || !overlay) return;

    const open = typeof force === 'boolean' ? force : !nav.classList.contains("active");
    nav.classList.toggle("active", open);
    overlay.classList.toggle("active", open);
    document.body.style.overflow = open ? 'hidden' : '';
    document.querySelectorAll('.menu-toggle[aria-expanded]')
        .forEach(btn => btn.setAttribute('aria-expanded', String(open)));
}

// --- DROPDOWN TOGGLE ---
function toggleDropdown() {
    const dropdown = document.getElementById("teamDropdown");
    const btn = document.querySelector(".dropdown-btn");
    if (!dropdown) return;
    const open = !dropdown.classList.contains("active");
    dropdown.classList.toggle("active", open);
    if (btn) {
        btn.classList.toggle("active", open);
        btn.setAttribute('aria-expanded', String(open));
    }
}

document.addEventListener('click', (e) => {
    if (e.target.closest('[data-nav-teams]')) {
        // "Teams" in the top bar opens the drawer with the team list already unfolded.
        toggleNav(true);
        const dropdown = document.getElementById("teamDropdown");
        if (dropdown && !dropdown.classList.contains('active')) toggleDropdown();
    } else if (e.target.closest('[data-nav-toggle]')) {
        toggleNav();
    } else if (e.target.closest('[data-dropdown-toggle]')) {
        toggleDropdown();
    } else if (e.target.closest('[data-theme-toggle]')) {
        cycleTheme();
    }
});

// The top bar slides away while reading down the page and comes back on the
// first scroll up, so it never sits over content for long.
(() => {
    const bar = document.querySelector('[data-topbar]');
    if (!bar) return;
    let last = window.scrollY;
    window.addEventListener('scroll', () => {
        const y = window.scrollY;
        if (Math.abs(y - last) < 6) return;
        bar.classList.toggle('is-tucked', y > last && y > bar.offsetHeight * 2);
        last = y;
    }, { passive: true });
})();

// Escape closes the navigation drawer.
document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
        const nav = document.getElementById("mySidenav");
        if (nav && nav.classList.contains('active')) toggleNav(false);
    }
});

// --- THEME TOGGLE ---
const THEME_LABELS = { light: 'Light theme', dark: 'Dark theme', system: 'Device theme' };

function paintThemeLabel() {
    if (!window.MephamTheme) return;
    const mode = window.MephamTheme.get();
    document.querySelectorAll('[data-theme-label]').forEach(el => {
        el.textContent = THEME_LABELS[mode] || THEME_LABELS.system;
    });
    document.querySelectorAll('[data-theme-toggle]').forEach(el => {
        el.setAttribute('title', `${THEME_LABELS[mode]} — click to change`);
    });
}

function cycleTheme() {
    if (!window.MephamTheme) return;
    const mode = window.MephamTheme.set(window.MephamTheme.next());
    paintThemeLabel();
    showToast(THEME_LABELS[mode], 'info');
}

document.addEventListener('DOMContentLoaded', paintThemeLabel);

// --- SMOOTH SCROLL FOR ANCHOR LINKS ---
document.querySelectorAll('a[href^="#"]').forEach(anchor => {
    anchor.addEventListener('click', function (e) {
        const href = this.getAttribute('href');
        if (href !== '#' && document.querySelector(href)) {
            e.preventDefault();
            document.querySelector(href).scrollIntoView({
                behavior: 'smooth',
                block: 'start'
            });
        }
    });
});

// --- ENHANCED INTERSECTION OBSERVER ---
document.addEventListener('DOMContentLoaded', () => {
    // Fade-in sections with staggered animation
    const fadeInSections = document.querySelectorAll('.fade-in-section');
    // Tells theme.js the reveal is running, so it leaves the sections hidden until scrolled to.
    window.MephamRevealReady = true;

    if (!('IntersectionObserver' in window)) {
        fadeInSections.forEach(section => section.classList.add('is-visible'));
        return;
    }

    // Reveal once the section's top is a little way into the viewport. A share of the
    // section's own height (the old threshold: 0.15) is never reached by a section more
    // than six or seven screens tall, which then stayed invisible.
    const observerOptions = {
        root: null,
        rootMargin: '0px 0px -10% 0px',
        threshold: 0
    };

    const fadeInObserver = new IntersectionObserver((entries) => {
        entries.forEach((entry, index) => {
            if (entry.isIntersecting) {
                // Add staggered delay for multiple elements
                setTimeout(() => {
                    entry.target.classList.add('is-visible');
                }, index * 100);
            }
        });
    }, observerOptions);

    fadeInSections.forEach(section => {
        fadeInObserver.observe(section);
    });



    // --- ENHANCED AWARD CARD INTERACTIONS ---
    const awardBoxes = document.querySelectorAll('.award-box:not(.is-zero)');

    awardBoxes.forEach(box => {
        box.addEventListener('mouseenter', function (e) {
            // Add slight tilt effect based on mouse position
            this.addEventListener('mousemove', tiltCard);
        });

        box.addEventListener('mouseleave', function () {
            this.removeEventListener('mousemove', tiltCard);
            this.style.transform = '';
        });
    });

    function tiltCard(e) {
        const card = e.currentTarget;
        const rect = card.getBoundingClientRect();
        const x = e.clientX - rect.left;
        const y = e.clientY - rect.top;

        const centerX = rect.width / 2;
        const centerY = rect.height / 2;

        const rotateX = (y - centerY) / 10;
        const rotateY = (centerX - x) / 10;

        card.style.transform = `perspective(1000px) rotateX(${rotateX}deg) rotateY(${rotateY}deg) translateY(-8px) scale(1.02)`;
    }

    // --- ANIMATED COUNTER FOR AWARD COUNTS ---
    const animateCounters = () => {
        const counters = document.querySelectorAll('.award-count');

        counters.forEach(counter => {
            const text = counter.textContent;
            const match = text.match(/×(\d+)/);

            if (match && parseInt(match[1]) > 0) {
                const target = parseInt(match[1]);
                let current = 0;
                const increment = target / 30;
                const duration = 1000;
                const stepTime = duration / 30;

                const timer = setInterval(() => {
                    current += increment;
                    if (current >= target) {
                        counter.textContent = `×${target}`;
                        clearInterval(timer);
                    } else {
                        counter.textContent = `×${Math.floor(current)}`;
                    }
                }, stepTime);
            }
        });
    };

    // Trigger counter animation when awards section is visible
    const awardSection = document.querySelector('.award-container');
    if (awardSection) {
        const counterObserver = new IntersectionObserver((entries) => {
            entries.forEach(entry => {
                if (entry.isIntersecting) {
                    animateCounters();
                    counterObserver.unobserve(entry.target);
                }
            });
        }, { threshold: 0.3 });

        counterObserver.observe(awardSection);
    }

    // Custom cursor removed per user request
    // --- SCROLL PROGRESS INDICATOR ---
    const scrollProgress = document.createElement('div');
    scrollProgress.style.cssText = `
        position: fixed;
        top: 0;
        left: 0;
        height: 3px;
        background: linear-gradient(90deg, #800000, #ffd700);
        z-index: 9999;
        transition: width 0.1s ease;
        width: 0;
    `;
    document.body.appendChild(scrollProgress);

    // One layout read and style write per frame, not per scroll event.
    let progressFrame = 0;
    window.addEventListener('scroll', () => {
        if (progressFrame) return;
        progressFrame = requestAnimationFrame(() => {
            progressFrame = 0;
            const windowHeight = document.documentElement.scrollHeight - document.documentElement.clientHeight;
            const scrolled = windowHeight > 0 ? (window.pageYOffset / windowHeight) * 100 : 0;
            scrollProgress.style.width = scrolled + '%';
        });
    }, { passive: true });



    // --- KEYBOARD NAVIGATION ---
    document.addEventListener('keydown', (e) => {
        // ESC key closes navigation
        if (e.key === 'Escape') {
            const nav = document.getElementById("mySidenav");
            const overlay = document.getElementById("overlay");

            if (nav.classList.contains('active')) {
                toggleNav();
            }
        }
    });

    // --- TIMELINE ANIMATION ---
    const timelineContainers = document.querySelectorAll('.timeline-card');

    if (timelineContainers.length > 0) {
        const timelineObserver = new IntersectionObserver((entries) => {
            entries.forEach((entry, index) => {
                if (entry.isIntersecting) {
                    setTimeout(() => {
                        entry.target.style.opacity = '0';
                        entry.target.style.transform = 'translateX(-30px)';
                        entry.target.style.transition = 'opacity 0.6s ease, transform 0.6s ease';

                        setTimeout(() => {
                            entry.target.style.opacity = '1';
                            entry.target.style.transform = 'translateX(0)';
                        }, 50);
                    }, index * 150);
                }
            });
        }, { threshold: 0.2 });

        timelineContainers.forEach(container => {
            timelineObserver.observe(container);
        });
    }

    // --- TEAM CARD STAGGER ANIMATION ---
    const teamCards = document.querySelectorAll('.team-card');

    if (teamCards.length > 0) {
        const teamObserver = new IntersectionObserver((entries) => {
            entries.forEach((entry) => {
                if (entry.isIntersecting) {
                    const cards = entry.target.querySelectorAll('.team-card');
                    cards.forEach((card, index) => {
                        setTimeout(() => {
                            card.style.opacity = '0';
                            card.style.transform = 'translateY(30px) scale(0.9)';
                            card.style.transition = 'opacity 0.5s ease, transform 0.5s ease';

                            setTimeout(() => {
                                card.style.opacity = '1';
                                card.style.transform = 'translateY(0) scale(1)';
                            }, 50);
                        }, index * 150);
                    });
                    teamObserver.unobserve(entry.target);
                }
            });
        }, { threshold: 0.3 });

        const teamSection = document.querySelector('.team-grid');
        if (teamSection) {
            teamObserver.observe(teamSection);
        }
    }


});

// Throttle function for scroll events
function throttle(func, limit) {
    let inThrottle;
    return function () {
        const args = arguments;
        const context = this;
        if (!inThrottle) {
            func.apply(context, args);
            inThrottle = true;
            setTimeout(() => inThrottle = false, limit);
        }
    };
}

// --- PERFORMANCE OPTIMIZATION ---
// Reduce animations on low-performance devices
if (navigator.hardwareConcurrency < 4) {
    document.documentElement.style.setProperty('--transition-slow', '0.3s ease');
    document.documentElement.style.setProperty('--transition-base', '0.2s ease');
}

// Respect user's motion preferences
if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    document.documentElement.style.setProperty('--transition-fast', '0.01s');
    document.documentElement.style.setProperty('--transition-base', '0.01s');
    document.documentElement.style.setProperty('--transition-slow', '0.01s');
}

// --- ANIMATED STAT COUNTERS (ENHANCED) ---
(function initStatCounters() {
    const statNumbers = document.querySelectorAll('.stat-number');

    if (statNumbers.length === 0) return;

    const animateNumber = (element) => {
        const text = element.textContent;
        const hasPlus = text.includes('+');
        const cleanNumber = parseInt(text.replace(/[^0-9]/g, ''));

        if (isNaN(cleanNumber) || cleanNumber === 0) return;

        let current = 0;
        const duration = 2000;
        const increment = cleanNumber / (duration / 16);
        const startTime = performance.now();

        element.classList.add('counting');

        const updateCounter = (currentTime) => {
            const elapsed = currentTime - startTime;
            const progress = Math.min(elapsed / duration, 1);

            // Easing function for smooth animation
            const easeOutQuart = 1 - Math.pow(1 - progress, 4);
            current = Math.floor(cleanNumber * easeOutQuart);

            element.textContent = current + (hasPlus ? '+' : '');

            if (progress < 1) {
                requestAnimationFrame(updateCounter);
            } else {
                element.textContent = cleanNumber + (hasPlus ? '+' : '');
                element.classList.remove('counting');
            }
        };

        requestAnimationFrame(updateCounter);
    };

    const statsSection = document.querySelector('.stats-section');
    if (statsSection) {
        const observer = new IntersectionObserver((entries) => {
            entries.forEach(entry => {
                if (entry.isIntersecting) {
                    statNumbers.forEach(num => animateNumber(num));
                    observer.unobserve(entry.target);
                }
            });
        }, { threshold: 0.5 });

        observer.observe(statsSection);
    }
})();

// --- TOAST NOTIFICATIONS ---
function showToast(message, type = 'info') {
    // Remove existing toast if any
    const existingToast = document.querySelector('.toast');
    if (existingToast) {
        existingToast.remove();
    }

    const ICONS_BY_TYPE = { success: 'circle-check-big', error: 'circle-x', info: 'info' };

    const toast = document.createElement('div');
    toast.className = `toast ${type}`;

    const icon = document.createElement('i');
    icon.setAttribute('data-lucide', ICONS_BY_TYPE[type] || ICONS_BY_TYPE.info);
    toast.appendChild(icon);

    const text = document.createElement('span');
    text.textContent = message;
    toast.appendChild(text);

    document.body.appendChild(toast);
    refreshLucideIcons();

    // Trigger show animation
    setTimeout(() => toast.classList.add('show'), 10);

    // Auto hide after 3 seconds
    setTimeout(() => {
        toast.classList.remove('show');
        setTimeout(() => toast.remove(), 300);
    }, 3000);
}

// --- ENHANCED FORM HANDLING ---
(function initFormHandling() {
    // Forms that post to the server themselves, or that own their submit
    // handler elsewhere in this file.
    const isSelfHandled = (form) =>
        form.hasAttribute('data-native-submit') ||
        form.id === 'contact-form' ||
        form.id === 'chatbot-form' ||
        (form.getAttribute('action') || '').startsWith('/admin');

    const shake = (input) => {
        input.style.animation = 'shake 0.5s ease';
        setTimeout(() => input.style.animation = '', 500);
    };

    const firstEmpty = (form) => {
        const required = form.querySelectorAll('[required]');
        let missing = null;
        required.forEach(input => {
            if (!input.value.trim()) {
                shake(input);
                missing = missing || input;
            }
        });
        return missing;
    };

    async function postJson(url, body) {
        const response = await fetch(url, {
            method: 'POST',
            headers: jsonHeaders(),
            body: JSON.stringify(body)
        });
        let data = {};
        try {
            data = await response.json();
        } catch (err) {
            /* non-JSON error page */
        }
        if (!response.ok) {
            throw new Error(data.error || 'Something went wrong. Please try again.');
        }
        return data;
    }

    // Maps a form to the endpoint and payload it should send.
    function describe(form) {
        if (form.id === 'sponsorForm') {
            return {
                url: '/api/contact',
                success: "Thanks! We'll be in touch about sponsorship.",
                payload: {
                    name: form.querySelector('[name="company"]')?.value || '',
                    email: form.querySelector('[name="email"]')?.value || '',
                    topic: 'sponsor',
                    website: form.querySelector('[name="website"]')?.value || '',
                    message: `Sponsorship level: ${form.querySelector('select')?.value || 'unspecified'}\n\n` +
                        (form.querySelector('textarea')?.value || '')
                }
            };
        }
        if (form.classList.contains('footer-newsletter-form')) {
            return {
                url: '/api/newsletter',
                success: "You're on the list!",
                payload: {
                    email: form.querySelector('input[type="email"]')?.value || '',
                    website: form.querySelector('[name="website"]')?.value || ''
                }
            };
        }
        return null;
    }

    document.querySelectorAll('form').forEach(form => {
        if (isSelfHandled(form)) return;
        const target = describe(form);
        if (!target) return;

        form.addEventListener('submit', async function (e) {
            e.preventDefault();

            const missing = firstEmpty(this);
            if (missing) {
                showToast('Please fill in all required fields', 'error');
                missing.focus();
                return;
            }

            const submitBtn = this.querySelector('button[type="submit"]');
            const originalBtnText = submitBtn ? submitBtn.textContent : 'Submit';
            const status = this.parentElement?.querySelector('[role="status"]');
            if (submitBtn) {
                submitBtn.disabled = true;
                submitBtn.textContent = 'Sending…';
            }

            const spec = describe(this);
            try {
                const data = await postJson(spec.url, spec.payload);
                const message = data.message || spec.success;
                showToast(message, 'success');
                if (status) status.textContent = message;
                this.reset();
            } catch (err) {
                showToast(err.message, 'error');
                if (status) status.textContent = err.message;
            } finally {
                if (submitBtn) {
                    submitBtn.disabled = false;
                    submitBtn.textContent = originalBtnText;
                }
            }
        });
    });

    // Add shake animation keyframes
    const shakeStyle = document.createElement('style');
    shakeStyle.textContent = `
        @keyframes shake {
            0%, 100% { transform: translateX(0); }
            20% { transform: translateX(-10px); }
            40% { transform: translateX(10px); }
            60% { transform: translateX(-10px); }
            80% { transform: translateX(10px); }
        }
    `;
    document.head.appendChild(shakeStyle);
})();



// --- CONTACT FORM (posts to the Flask API, not Google Forms) ---
(function initContactForm() {
    const form = document.getElementById('contact-form');
    if (!form) return;

    const successBanner = document.getElementById('form-success');
    const errorBanner = document.getElementById('form-error');
    let hideTimer = null;

    function showBanner(banner, text) {
        [successBanner, errorBanner].forEach(el => el?.classList.remove('is-visible'));
        if (!banner) return;
        if (text) banner.textContent = text;
        banner.classList.add('is-visible');
        clearTimeout(hideTimer);
        hideTimer = setTimeout(() => banner.classList.remove('is-visible'), 6000);
    }

    // --- Live character counter on the message field ---
    const messageField = form.querySelector('[name="message"]');
    const counter = form.querySelector('[data-counter-current]');
    if (messageField && counter) {
        const limit = Number(messageField.getAttribute('maxlength')) || 4000;
        const updateCounter = () => {
            const used = messageField.value.length;
            counter.textContent = used;
            counter.parentElement.classList.toggle('is-near-limit', used > limit * 0.9);
        };
        messageField.addEventListener('input', updateCounter);
        updateCounter();
    }

    // --- Inline field validation ---
    function fieldError(name, value) {
        const text = value.trim();
        if (name === 'name') {
            return text ? '' : 'Please enter your name.';
        }
        if (name === 'email') {
            if (!text) return 'Please enter your email address.';
            // Same shape check the API applies, so the user sees it before the round trip.
            const at = text.indexOf('@');
            const local = at > -1 ? text.slice(0, at) : '';
            const domain = at > -1 ? text.slice(at + 1) : '';
            if (!local || !domain.includes('.') || domain.startsWith('.') || domain.endsWith('.')) {
                return 'Please enter a valid email address.';
            }
            return '';
        }
        if (name === 'message') {
            return text ? '' : 'Please enter a message.';
        }
        return '';
    }

    function setFieldError(field, message) {
        const slot = form.querySelector(`[data-error-for="${field.name}"]`);
        field.classList.toggle('has-error', Boolean(message));
        field.setAttribute('aria-invalid', message ? 'true' : 'false');
        if (slot) {
            slot.textContent = message;
            slot.classList.toggle('is-visible', Boolean(message));
        }
    }

    const validatedFields = ['name', 'email', 'message']
        .map(name => form.querySelector(`[name="${name}"]`))
        .filter(Boolean);

    validatedFields.forEach(field => {
        field.addEventListener('blur', () => setFieldError(field, fieldError(field.name, field.value)));
        field.addEventListener('input', () => {
            if (field.classList.contains('has-error')) {
                setFieldError(field, fieldError(field.name, field.value));
            }
        });
    });

    // --- Channel switch rewrites the form's guidance and the message label ---
    // The copy for each channel is on its radio (data-lede, data-label), edited in Site settings.
    const channelInputs = [...document.querySelectorAll('[name="topic"]')];
    const ledeEl = document.querySelector('[data-channel-lede]');
    const messageLabel = document.querySelector('[data-message-label]');

    function applyChannel(value) {
        const input = channelInputs.find(i => i.value === value) || channelInputs[channelInputs.length - 1];
        if (!input) return;
        if (ledeEl && input.dataset.lede) ledeEl.textContent = input.dataset.lede;
        if (messageLabel && input.dataset.label) messageLabel.textContent = input.dataset.label;
    }

    channelInputs.forEach(input => {
        input.addEventListener('change', () => applyChannel(input.value));
    });

    applyChannel(channelInputs.find(i => i.checked)?.value || 'join');

    form.addEventListener('submit', async (e) => {
        e.preventDefault();

        // Stop at the first invalid field rather than making the user wait on a round trip.
        let firstInvalid = null;
        validatedFields.forEach(field => {
            const message = fieldError(field.name, field.value);
            setFieldError(field, message);
            if (message && !firstInvalid) firstInvalid = field;
        });
        if (firstInvalid) {
            firstInvalid.focus();
            return;
        }

        const submitBtn = form.querySelector('button[type="submit"]');
        const originalHTML = submitBtn ? submitBtn.innerHTML : '';
        if (submitBtn) {
            submitBtn.disabled = true;
            submitBtn.textContent = 'Transmitting...';
        }

        const payload = {
            name: form.querySelector('[name="name"]')?.value || '',
            email: form.querySelector('[name="email"]')?.value || '',
            message: form.querySelector('[name="message"]')?.value || '',
            // The channel radios sit outside the <form> and join it via form="contact-form".
            topic: document.querySelector('[name="topic"]:checked')?.value || '',
            website: form.querySelector('[name="website"]')?.value || ''
        };

        try {
            const response = await fetch('/api/contact', {
                method: 'POST',
                headers: jsonHeaders(),
                body: JSON.stringify(payload)
            });
            const data = await response.json().catch(() => ({}));

            if (response.ok) {
                form.reset();
                if (counter) {
                    counter.textContent = '0';
                    counter.parentElement.classList.remove('is-near-limit');
                }
                validatedFields.forEach(field => setFieldError(field, ''));
                showBanner(successBanner);
                showToast('Message sent!', 'success');
            } else {
                showBanner(errorBanner, data.error || 'Something went wrong. Please try again.');
                showToast(data.error || 'Message not sent.', 'error');
            }
        } catch (err) {
            console.error('Contact submission error:', err);
            showBanner(errorBanner, 'Could not reach the server. Please try again later.');
            showToast('Could not reach the server.', 'error');
        } finally {
            if (submitBtn) {
                submitBtn.disabled = false;
                submitBtn.innerHTML = originalHTML;
                window.lucide?.createIcons();
            }
        }
    });
})();

// --- MEETING STATUS (is the lab open right now?) ---
// The schedule comes from data attributes (Site settings → Meetings), and "now" is
// read in the club's time zone, so a visitor elsewhere still sees the right answer.
(function initMeetingStatus() {
    const badge = document.querySelector('[data-meeting-status]');
    if (!badge) return;

    const text = badge.querySelector('.status-text');
    const days = (badge.dataset.days || '').split(',').filter(Boolean).map(Number);
    const toMinutes = hhmm => {
        const [h, m] = (hhmm || '0:0').split(':').map(Number);
        return h * 60 + m;
    };
    const start = toMinutes(badge.dataset.start || '15:00');
    const end = toMinutes(badge.dataset.end || '17:00');
    const startLabel = badge.dataset.startLabel || '3:00 PM';
    const endLabel = badge.dataset.endLabel || '5:00 PM';
    const DAY_NAMES = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
    const WEEKDAYS = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 };

    function clubNow() {
        try {
            const parts = new Intl.DateTimeFormat('en-US', {
                timeZone: badge.dataset.tz || undefined, weekday: 'short', hour: 'numeric', minute: 'numeric',
                hourCycle: 'h23',
            }).formatToParts(new Date());
            const get = type => parts.find(p => p.type === type)?.value;
            return { day: WEEKDAYS[get('weekday')], minutes: Number(get('hour')) * 60 + Number(get('minute')) };
        } catch (err) {
            const now = new Date();
            return { day: now.getDay(), minutes: now.getHours() * 60 + now.getMinutes() };
        }
    }

    function render() {
        if (!days.length) {
            text.textContent = 'Meeting times coming soon';
            return;
        }
        const now = clubNow();
        if (days.includes(now.day) && now.minutes >= start && now.minutes < end) {
            badge.classList.add('is-open');
            text.textContent = `In the lab right now — until ${endLabel}`;
            return;
        }

        badge.classList.remove('is-open');

        // Walk forward to the next meeting day, counting today only if it hasn't started yet.
        for (let offset = 0; offset <= 7; offset++) {
            const day = (now.day + offset) % 7;
            if (!days.includes(day)) continue;
            if (offset === 0 && now.minutes >= start) continue;

            const when = offset === 0 ? 'today' : offset === 1 ? 'tomorrow' : DAY_NAMES[day];
            text.textContent = `Next meeting ${when} at ${startLabel}`;
            return;
        }
    }

    render();
    setInterval(render, 60000);
})();

// --- MAP FACADE (only contacts Google once the visitor asks for the map) ---
(function initMapFacade() {
    const facade = document.querySelector('.contact-map-facade');
    if (!facade) return;

    const button = facade.querySelector('.contact-map-load');
    button?.addEventListener('click', () => {
        const iframe = document.createElement('iframe');
        iframe.src = facade.dataset.mapSrc;
        iframe.className = 'map-embed';
        iframe.title = facade.dataset.mapTitle;
        iframe.loading = 'lazy';
        iframe.referrerPolicy = 'no-referrer-when-downgrade';
        iframe.allowFullscreen = true;
        facade.replaceChildren(iframe);
        facade.classList.add('is-loaded');
    });
})();


// --- FAQ ACCORDION ---
(function initFAQ() {
    const faqItems = document.querySelectorAll('.faq-item');

    if (faqItems.length === 0) return;

    faqItems.forEach(item => {
        const question = item.querySelector('.faq-question');
        question.addEventListener('click', () => {
            // Close other items
            faqItems.forEach(other => {
                if (other !== item) {
                    other.classList.remove('active');
                    other.querySelector('.faq-question')?.setAttribute('aria-expanded', 'false');
                }
            });
            // Toggle current item
            const nowOpen = item.classList.toggle('active');
            question.setAttribute('aria-expanded', String(nowOpen));
        });
    });
})();


// --- PROGRESS BAR ANIMATION ---
(function initProgressBars() {
    const progressBars = document.querySelectorAll('.progress-fill');

    if (progressBars.length === 0) return;

    const observer = new IntersectionObserver((entries) => {
        entries.forEach(entry => {
            if (entry.isIntersecting) {
                const bar = entry.target;
                const width = bar.dataset.progress || '0';
                bar.style.width = width + '%';
                observer.unobserve(bar);
            }
        });
    }, { threshold: 0.5 });

    progressBars.forEach(bar => {
        bar.style.width = '0';
        observer.observe(bar);
    });
})();
// --- COUNTDOWN TIMER ---
(function initCountdown() {
    const daysEl = document.getElementById('days');
    const hoursEl = document.getElementById('hours');
    const minutesEl = document.getElementById('minutes');
    const secondsEl = document.getElementById('seconds');

    if (!daysEl) return;

    const dateEl = document.querySelector('[data-countdown-date]');
    if (!dateEl) {
        document.querySelector('.countdown-section')?.setAttribute('hidden', '');
        return;
    }

    // The next competition's date comes from the template as a data attribute
    // (an inline script would be blocked by the public page CSP).
    const dateStr = dateEl.dataset.countdownDate;
    const countDownDate = new Date(dateStr).getTime();

    // The server already filled in the numbers; tick straight away so they never jump a second later.
    const tick = function () {
        const now = new Date().getTime();
        const distance = countDownDate - now;

        // Time calculations
        const days = Math.floor(distance / (1000 * 60 * 60 * 24));
        const hours = Math.floor((distance % (1000 * 60 * 60 * 24)) / (1000 * 60 * 60));
        const minutes = Math.floor((distance % (1000 * 60 * 60)) / (1000 * 60));
        const seconds = Math.floor((distance % (1000 * 60)) / 1000);

        // Display results with leading zeros
        daysEl.textContent = days < 10 ? '0' + days : days;
        hoursEl.textContent = hours < 10 ? '0' + hours : hours;
        minutesEl.textContent = minutes < 10 ? '0' + minutes : minutes;
        secondsEl.textContent = seconds < 10 ? '0' + seconds : seconds;

        // If the count down is finished, write some text
        if (distance < 0) {
            clearInterval(updateTimer);
            const day = document.createElement('h3');
            day.className = 'countdown-today';
            day.textContent = 'Competition day';
            document.querySelector('.countdown-container').replaceChildren(day);
        }
    };
    const updateTimer = setInterval(tick, 1000);
    tick();
})();
/* ============================================
   SITE SEARCH
   ============================================ */
(function initSearch() {
    // Built by the server (search_index in api/index.py) so team pages match the teams that exist.
    let pages = [];
    try {
        pages = JSON.parse(document.getElementById('search-pages')?.textContent || '[]');
    } catch (err) {
        pages = [];
    }
    // Admins also get every dashboard tab, setting, person, team and event
    // (admin_search_items in api/index.py), fetched each time the box opens.
    let adminItems = [];
    const MAX_SHOWN = 40;

    const signedIn = () => document.body.hasAttribute('data-current-user');
    const overlayEl = () => document.querySelector('.search-overlay');
    const inputEl = () => document.getElementById('site-search');
    const resultsEl = () => document.querySelector('.search-results');

    // Every word has to appear somewhere; a match in the title ranks above one in the
    // description, and that above one in the keywords (for a setting, its current text).
    function doSearch(query) {
        const q = query.toLowerCase();
        const words = q.split(/\s+/).filter(Boolean);
        if (q.length < 2 || !words.length) return [];
        const hits = [];
        pages.concat(adminItems).forEach((p, order) => {
            if (p.members && !signedIn()) return;
            const title = p.title.toLowerCase();
            const desc = p.desc.toLowerCase();
            const all = `${title} ${desc} ${p.keywords.toLowerCase()}`;
            if (!words.every(word => all.includes(word))) return;
            let score = 0;
            if (title === q) score = 5;
            else if (title.startsWith(q)) score = 4;
            else if (words.every(word => title.includes(word))) score = 3;
            else if (words.some(word => title.includes(word))) score = 2;
            else if (words.every(word => desc.includes(word))) score = 1;
            hits.push({ p: Object.assign({}, p, { quote: p.kind === 'Setting' ? quoteFrom(p.keywords, words) : '' }), score, order });
        });
        return hits.sort((a, b) => b.score - a.score || a.order - b.order).map(hit => hit.p);
    }

    // The part of a setting's own text that matched, so it is clear why it came up.
    function quoteFrom(text, words) {
        const lower = text.toLowerCase();
        const at = words.map(word => lower.indexOf(word)).filter(i => i !== -1).sort((a, b) => a - b)[0];
        if (at === undefined) return '';
        const start = Math.max(0, at - 30);
        const end = Math.min(text.length, at + 70);
        return (start > 0 ? '…' : '') + text.slice(start, end).trim() + (end < text.length ? '…' : '');
    }

    function resultItem(h) {
        const item = document.createElement('a');
        item.className = 'search-result-item';
        item.href = h.url;
        item.setAttribute('role', 'option');

        const title = document.createElement('div');
        title.className = 'result-title';
        title.textContent = h.title;
        if (h.kind) {
            const kind = document.createElement('span');
            kind.className = 'result-kind';
            kind.textContent = h.kind;
            title.append(kind);
        }

        const desc = document.createElement('div');
        desc.className = 'result-desc';
        desc.textContent = h.desc;

        item.append(title, desc);
        if (h.quote) {
            const quote = document.createElement('div');
            quote.className = 'result-desc result-quote';
            quote.textContent = `“${h.quote}”`;
            item.append(quote);
        }
        return item;
    }

    function setActive(item) {
        resultsEl()?.querySelectorAll('.search-result-item.is-active').forEach(node => {
            node.classList.remove('is-active');
            node.removeAttribute('aria-selected');
        });
        if (!item) return;
        item.classList.add('is-active');
        item.setAttribute('aria-selected', 'true');
        item.scrollIntoView({ block: 'nearest' });
    }

    function render() {
        const results = resultsEl();
        const input = inputEl();
        if (!results || !input) return;
        const q = input.value.trim();
        results.textContent = '';
        // Nothing typed yet: an admin sees the things admins do most.
        const hits = q.length < 2 ? adminItems.filter(item => item.kind === 'Action') : doSearch(q);
        input.setAttribute('aria-expanded', hits.length ? 'true' : 'false');
        if (q.length >= 2 && hits.length === 0) {
            const empty = document.createElement('div');
            empty.className = 'search-no-results';
            empty.textContent = 'No results found.';
            results.appendChild(empty);
            return;
        }
        hits.slice(0, MAX_SHOWN).forEach(h => results.appendChild(resultItem(h)));
        if (hits.length > MAX_SHOWN) {
            const more = document.createElement('div');
            more.className = 'search-no-results';
            more.textContent = `${hits.length - MAX_SHOWN} more. Keep typing to narrow it down.`;
            results.appendChild(more);
        }
        if (q.length >= 2) setActive(results.querySelector('.search-result-item'));
    }

    function loadAdminItems() {
        const url = overlayEl()?.dataset.adminIndex;
        if (!url) return;
        fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
            .then(response => (response.ok ? response.json() : { items: adminItems }))
            .then(data => {
                adminItems = data.items || [];
                if (overlayEl()?.classList.contains('active')) render();
            })
            .catch(() => {});
    }

    document.addEventListener('click', function (e) {
        if (e.target.closest('[data-open-search]')) {
            e.preventDefault();
            openSearch();
        } else if (e.target.closest('.search-close') || e.target === overlayEl()
            // A result on this same page (a dashboard tab, a setting) does not reload it.
            || e.target.closest('.search-result-item')) {
            closeSearch();
        }
    });

    document.addEventListener('keydown', function (e) {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
            e.preventDefault();
            openSearch();
            return;
        }
        if (!overlayEl()?.classList.contains('active')) return;
        if (e.key === 'Escape') {
            closeSearch();
        } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            const items = Array.from(resultsEl().querySelectorAll('.search-result-item'));
            if (!items.length) return;
            e.preventDefault();
            const at = items.findIndex(item => item.classList.contains('is-active'));
            const step = e.key === 'ArrowDown' ? 1 : -1;
            setActive(items[(at + step + items.length) % items.length] || items[0]);
        } else if (e.key === 'Enter' && e.target.closest('.search-input-wrapper input')) {
            // Enter opens the highlighted result (the first, until the arrow keys move it).
            e.preventDefault();
            (resultsEl().querySelector('.search-result-item.is-active')
                || resultsEl().querySelector('.search-result-item'))?.click();
        }
    });

    function openSearch() {
        const overlay = overlayEl();
        if (!overlay) return;
        overlay.classList.add('active');
        const input = overlay.querySelector('input');
        if (input) { input.value = ''; input.focus(); }
        render();
        loadAdminItems();
        // Close the side nav if it is open, then lock page scroll for the overlay.
        toggleNav(false);
        document.body.style.overflow = 'hidden';
    }

    function closeSearch() {
        const overlay = overlayEl();
        if (!overlay || !overlay.classList.contains('active')) return;
        overlay.classList.remove('active');
        document.body.style.overflow = '';
    }

    document.addEventListener('input', function (e) {
        if (e.target.closest('.search-input-wrapper input')) render();
    });
})();


/* ============================================
   GLOSSARY SEARCH / FILTER
   ============================================ */
(function initGlossarySearch() {
    document.addEventListener('input', function (e) {
        const input = e.target.closest('#glossarySearch');
        if (!input) return;
        const q = input.value.toLowerCase().trim();
        const terms = document.querySelectorAll('.glossary-term');
        const sections = document.querySelectorAll('.glossary-section');

        terms.forEach(function (term) {
            const dt = term.querySelector('dt');
            const dd = term.querySelector('dd');
            const text = (dt ? dt.textContent : '') + ' ' + (dd ? dd.textContent : '');
            term.style.display = text.toLowerCase().includes(q) || q === '' ? '' : 'none';
        });

        // Hide empty sections
        sections.forEach(function (sec) {
            const visible = sec.querySelectorAll('.glossary-term:not([style*="display: none"])');
            sec.style.display = visible.length > 0 || q === '' ? '' : 'none';
        });
    });
})();

/* ============================================
   SAFETY QUIZ ENGINE
   ============================================ */
(function initSafetyQuiz() {
    if (!document.getElementById('quizContainer')) return;

    const questions = [
        { q: 'What should you always wear when operating power tools?', opts: ['Sandals', 'Safety glasses and closed-toe shoes', 'Headphones', 'A cape'], a: 1 },
        { q: 'What is the first thing you should do in case of a fire in the workshop?', opts: ['Continue working', 'Alert others and evacuate', 'Try to extinguish it alone', 'Take a photo'], a: 1 },
        { q: 'Which of these is NOT proper workshop attire?', opts: ['Closed-toe shoes', 'Safety glasses', 'Loose-hanging jewelry', 'Tied-back long hair'], a: 2 },
        { q: 'What should you do before using any power tool?', opts: ['Skip the manual', 'Inspect the tool and ensure it is in working order', 'Let a friend try it first', 'Guess how it works'], a: 1 },
        { q: 'Where should chemicals and solvents be stored?', opts: ['Next to food', 'In a ventilated, labeled cabinet', 'Under a desk', 'In a backpack'], a: 1 },
        { q: 'What does PPE stand for?', opts: ['Pretty Perfect Equipment', 'Personal Protective Equipment', 'Professional Power Electronics', 'Portable Precision Engine'], a: 1 },
        { q: 'When should you report an injury in the workshop?', opts: ['Never', 'Only if it is serious', 'Immediately, no matter how small', 'Next week'], a: 2 },
        { q: 'What is the proper way to carry scissors or sharp tools?', opts: ['Run with them', 'Point-down at your side', 'Toss them to your teammate', 'In your pocket'], a: 1 },
        { q: 'What should the workshop floor be free of?', opts: ['Robots', 'Tripping hazards and spills', 'Tables', 'Students'], a: 1 },
        { q: 'Who is responsible for safety in the workshop?', opts: ['Only the teacher', 'Only the safety captain', 'Everyone', 'The principal'], a: 2 },
    ];

    let current = 0;
    let answers = new Array(questions.length).fill(-1);
    const container = document.getElementById('quizContainer');

    function render() {
        if (current >= questions.length) {
            showResults();
            return;
        }
        const cq = questions[current];
        const progress = ((current) / questions.length) * 100;
        container.innerHTML = `
            <div class="quiz-progress" role="progressbar" aria-label="Quiz progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(progress)}"><div class="quiz-progress-fill"></div></div>
            <div class="quiz-question-card">
                <div class="quiz-question-num">Question ${current + 1} of ${questions.length}</div>
                <div class="quiz-question-text">${cq.q}</div>
                <div class="quiz-options">
                    ${cq.opts.map((o, i) => `<button type="button" class="quiz-option ${answers[current] === i ? 'selected' : ''}" data-idx="${i}" aria-pressed="${answers[current] === i}">${o}</button>`).join('')}
                </div>
            </div>
            <div class="quiz-nav">
                <button type="button" class="quiz-btn" data-quiz-nav="prev" ${current === 0 ? 'disabled' : ''}><i data-lucide="arrow-left"></i> Back</button>
                <button type="button" class="quiz-btn quiz-btn-primary" data-quiz-nav="next" ${answers[current] === -1 ? 'disabled' : ''}>
                    ${current === questions.length - 1 ? 'Finish' : 'Next <i data-lucide="arrow-right"></i>'}
                </button>
            </div>
        `;
        // Set through the DOM rather than an inline style attribute.
        container.querySelector('.quiz-progress-fill').style.width = `${progress}%`;
        refreshLucideIcons();
    }

    // One delegated listener for answers and navigation. The public page runs
    // under a CSP with no inline script, so injected onclick= attributes are
    // blocked; data attributes plus this handler are not.
    container.addEventListener('click', function (e) {
        const opt = e.target.closest('.quiz-option');
        if (opt) {
            answers[current] = parseInt(opt.dataset.idx, 10);
            render();
            return;
        }

        const nav = e.target.closest('[data-quiz-nav]');
        if (!nav || nav.disabled) return;
        const action = nav.dataset.quizNav;
        if (action === 'next' && answers[current] !== -1) {
            current++;
        } else if (action === 'prev' && current > 0) {
            current--;
        } else if (action === 'restart') {
            current = 0;
            answers = new Array(questions.length).fill(-1);
        } else {
            return;
        }
        render();
        container.scrollIntoView({ block: 'start', behavior: 'smooth' });
    });

    function showResults() {
        let score = 0;
        questions.forEach((q, i) => { if (answers[i] === q.a) score++; });
        const pct = Math.round((score / questions.length) * 100);
        const pass = pct >= 70;
        container.innerHTML = `
            <div class="quiz-results">
                <div class="quiz-score-circle ${pass ? 'pass' : 'fail'}">${pct}%</div>
                <h2 class="quiz-results-title">${pass ? '<i data-lucide="party-popper"></i> You Passed!' : '<i data-lucide="circle-x"></i> Not Quite'}</h2>
                <p class="quiz-results-text">You got ${score} out of ${questions.length} correct.
                ${pass ? 'Great job — you know your workshop safety!' : 'Review the safety guidelines and try again.'}</p>
                <button type="button" class="quiz-btn quiz-btn-primary" data-quiz-nav="restart">Try Again</button>
            </div>
        `;
        refreshLucideIcons();
    }

    // Initial render on DOMContentLoaded
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', render);
    } else {
        render();
    }
})();

/* ============================================
   CUSTOM CHATBOT UI & LOGIC
   ============================================ */
(function initCustomChatbot() {
    const bubble = document.getElementById('chatbot-bubble');
    const windowEl = document.getElementById('chatbot-window');
    const closeBtn = document.getElementById('chatbot-close');
    const form = document.getElementById('chatbot-form');
    const input = document.getElementById('chatbot-input');
    const messagesContainer = document.getElementById('chatbot-messages');

    if (!bubble || !windowEl) return;

    let isTyping = false;

    // The conversation so far, sent with each message so Steven can follow up,
    // and kept for this tab so it survives moving between pages. The server
    // trims what it forwards; this only bounds what the tab remembers.
    const HISTORY_KEY = 'mepham-chat-history';
    const HISTORY_KEPT = 20;
    const HISTORY_SENT = 6;
    let history = [];
    try {
        const saved = JSON.parse(sessionStorage.getItem(HISTORY_KEY) || '[]');
        if (Array.isArray(saved)) history = saved.slice(-HISTORY_KEPT);
    } catch (err) { /* storage blocked or corrupt: start fresh */ }

    function remember(role, content) {
        history.push({ role, content });
        history = history.slice(-HISTORY_KEPT);
        try {
            sessionStorage.setItem(HISTORY_KEY, JSON.stringify(history));
        } catch (err) { /* storage blocked: the chat still works for this page */ }
    }

    // marked and DOMPurify only render bot replies, so they are fetched the
    // first time the chat opens instead of on every page. They are served from
    // static/js/vendor (the same pinned files the CDNs served, checked against the
    // same SRI hashes), so the CSP no longer has to allow any outside script host.
    const VENDOR_DIR = new URL('vendor/', (document.currentScript && document.currentScript.src)
        || (window.location.origin + '/static/js/script.js')).href;
    const RENDERER_SCRIPTS = [
        [VENDOR_DIR + 'marked-9.1.6.min.js',
            'sha384-odPBjvtXVM/5hOYIr3A1dB+flh0c3wAT3bSesIOqEGmyUA4JoKf/YTWy0XKOYAY7'],
        [VENDOR_DIR + 'dompurify-3.1.6.min.js',
            'sha384-+VfUPEb0PdtChMwmBcBmykRMDd+v6D/oFmB3rZM/puCMDYcIvF968OimRh4KQY9a'],
    ];
    let rendererReady = null;

    function loadRenderer() {
        if (!rendererReady) {
            rendererReady = Promise.all(RENDERER_SCRIPTS.map(([src, integrity]) => new Promise(resolve => {
                const script = document.createElement('script');
                script.src = src;
                script.integrity = integrity;
                // A failed load resolves too: addMessage falls back to plain text.
                script.onload = script.onerror = () => resolve();
                document.head.appendChild(script);
            })));
        }
        return rendererReady;
    }

    // Earlier messages from this tab are drawn the first time the chat opens,
    // once the markdown renderer has loaded.
    let restored = false;

    async function restoreHistory() {
        if (restored) return;
        restored = true;
        if (!history.length) return;
        await loadRenderer();
        history.forEach(turn => addMessage(turn.content, turn.role === 'assistant' ? 'bot' : 'user'));
    }

    // Toggle Window
    function setChatOpen(open) {
        windowEl.classList.toggle('active', open);
        bubble.setAttribute('aria-expanded', String(open));
    }

    bubble.addEventListener('click', () => {
        setChatOpen(!windowEl.classList.contains('active'));
        if (windowEl.classList.contains('active')) {
            loadRenderer();
            restoreHistory();
            // The window fades in from visibility: hidden, and a hidden field refuses
            // focus, so when the first try does not take, try again once it has faded in.
            input.focus();
            if (document.activeElement !== input) {
                windowEl.addEventListener('transitionend', () => {
                    if (windowEl.classList.contains('active')) input.focus();
                }, { once: true });
            }
        }
    });

    closeBtn.addEventListener('click', () => {
        setChatOpen(false);
        bubble.focus();
    });

    // Escape closes the chat and hands focus back to the button that opened it.
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && windowEl.classList.contains('active')) {
            setChatOpen(false);
            bubble.focus();
        }
    });

    // Helper: Add Message to UI
    function addMessage(text, sender) {
        const containerDiv = document.createElement('div');
        containerDiv.className = `chatbot-msg-container ${sender}`;

        const msgDiv = document.createElement('div');
        msgDiv.className = `chatbot-msg ${sender}`;

        // Parse markdown for the bot, sanitized against XSS before insertion
        // Model output is steerable by whoever types the prompt, so it is only
        // rendered as HTML when the sanitizer is actually present. If the
        // DOMPurify CDN failed to load, show plain text instead of raw HTML.
        if (sender === 'bot' && window.marked && window.DOMPurify) {
            msgDiv.innerHTML = DOMPurify.sanitize(marked.parse(text));
        } else {
            msgDiv.textContent = text;
        }

        containerDiv.appendChild(msgDiv);

        if (sender === 'bot') {
            const footerDiv = document.createElement('div');
            footerDiv.className = 'chatbot-bot-footer';
            footerDiv.innerHTML = '<i data-lucide="sparkles"></i> This conversation is handled by Steven.';
            containerDiv.appendChild(footerDiv);
        }

        messagesContainer.appendChild(containerDiv);
        messagesContainer.scrollTop = messagesContainer.scrollHeight;
        refreshLucideIcons();
    }

    // Helper: Add/Remove Typing Indicator
    function setTyping(typing) {
        isTyping = typing;
        if (typing) {
            const containerDiv = document.createElement('div');
            containerDiv.className = 'chatbot-msg-container bot chatbot-typing-container';
            containerDiv.id = 'chatbot-typing-indicator';

            const typingDiv = document.createElement('div');
            typingDiv.className = 'chatbot-msg bot chatbot-typing';
            typingDiv.textContent = 'Steven is thinking...';

            containerDiv.appendChild(typingDiv);

            messagesContainer.appendChild(containerDiv);
            messagesContainer.scrollTop = messagesContainer.scrollHeight;
        } else {
            const ind = document.getElementById('chatbot-typing-indicator');
            if (ind) ind.remove();
        }
    }

    // Handle Submit
    form.addEventListener('submit', async (e) => {
        e.preventDefault();
        if (isTyping) return;

        const text = input.value.trim();
        if (!text) return;

        // 1. Add User Message
        await restoreHistory();
        addMessage(text, 'user');
        input.value = '';

        // 2. Show Typing
        setTyping(true);

        // 3. Fetch from Backend
        try {
            const response = await fetch('/api/chat', {
                method: 'POST',
                headers: jsonHeaders(),
                body: JSON.stringify({ message: text, history: history.slice(-HISTORY_SENT) })
            });

            const data = await response.json().catch(() => ({}));
            // Make sure the renderer has had its chance before the reply shows.
            await loadRenderer();
            setTyping(false);

            if (!response.ok) {
                addMessage(data.error || 'Sorry, I encountered an error connecting to the server.', 'bot');
                return;
            }

            if (data.reply) {
                addMessage(data.reply, 'bot');
                // Only answered turns are remembered, so a failed send can be retried cleanly.
                remember('user', text);
                remember('assistant', data.reply);
            } else {
                addMessage('Sorry, I did not understand that.', 'bot');
            }

        } catch (error) {
            console.error('Chatbot Error:', error);
            setTyping(false);
            addMessage('Sorry, there was a network error.', 'bot');
        }
    });
})();


// --- ANNOUNCEMENT BAR (Site settings → Announcement bar) ---
// A closed announcement stays closed until its text changes.
(function initAnnouncement() {
    const bar = document.querySelector('.site-announcement');
    if (!bar) return;
    const key = 'mepham-announcement-closed';
    try {
        if (localStorage.getItem(key) === bar.dataset.announcement) {
            bar.remove();
            return;
        }
    } catch (err) { /* storage blocked: just show it */ }
    bar.querySelector('[data-announcement-close]')?.addEventListener('click', () => {
        try { localStorage.setItem(key, bar.dataset.announcement); } catch (err) { /* ignore */ }
        bar.remove();
    });
})();
