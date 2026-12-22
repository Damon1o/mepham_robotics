// Auth pages: password visibility toggle, confirm-password match, single submit
document.querySelectorAll('.password-toggle').forEach(button => {
    const input = document.getElementById(button.getAttribute('aria-controls'));
    if (!input) return;
    button.addEventListener('click', () => {
        const show = input.type === 'password';
        input.type = show ? 'text' : 'password';
        button.setAttribute('aria-pressed', String(show));
        button.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
        button.classList.add('was-used');  // the eye that swaps in blinks open
    });
});

// Any auth form with a confirm field (reset password, sign-up, account) checks the match live.
const confirmForm = document.querySelector('.auth-form #confirm_password')?.form;
const confirmTarget = confirmForm?.querySelector('#password, #new_password');
if (confirmForm && confirmTarget) {
    const password = confirmTarget;
    const confirm = confirmForm.querySelector('#confirm_password');
    const checkMatch = () => {
        confirm.setCustomValidity(confirm.value && confirm.value !== password.value ? 'Passwords do not match.' : '');
    };
    password.addEventListener('input', checkMatch);
    confirm.addEventListener('input', checkMatch);
}

document.querySelectorAll('.auth-form').forEach(form => {
    form.addEventListener('submit', () => {
        const submit = form.querySelector('[type="submit"]');
        if (!submit) return;
        submit.disabled = true;
        submit.classList.add('is-busy');
        submit.setAttribute('aria-busy', 'true');
    });
});

// Re-enable buttons when the page is restored from the back/forward cache
window.addEventListener('pageshow', () => {
    document.querySelectorAll('.auth-form [type="submit"]').forEach(button => {
        button.disabled = false;
        button.classList.remove('is-busy');
        button.removeAttribute('aria-busy');
    });
});
