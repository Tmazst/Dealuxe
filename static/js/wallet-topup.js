(() => {
    const form = document.getElementById('walletTopupForm');
    if (!form) return;

    const amount = document.getElementById('topupAmount');
    const submit = document.getElementById('topupBtn');
    const result = document.getElementById('topupResult');
    const retry = document.getElementById('topupRetry');
    const balance = document.getElementById('walletRealBalance');
    const history = document.getElementById('walletTransactions');
    const emptyHistory = document.getElementById('walletTransactionsEmpty');
    const rows = history.tBodies[0];
    let reference = form.dataset.pendingReference || null;
    let cashIssue = window.WalletIdentity.read(form);

    submit.addEventListener('click', event => {
        if (window.WalletIdentity.prompt(cashIssue)) event.preventDefault();
    });

    function show(message, state = 'pending') {
        result.dataset.state = state;
        if (result.textContent !== message) result.textContent = message;
    }

    function updateWallet(payment) {
        balance.textContent = `E${payment.balance}`;
        let row = Array.from(rows.rows).find(item => item.dataset.reference === payment.reference);
        if (!row) {
            row = rows.insertRow(0);
            row.dataset.reference = payment.reference;
            row.insertCell().textContent = payment.created_at;
            row.insertCell().textContent = 'Wallet Topup';
            row.insertCell().textContent = `Reference: ${payment.reference}`;
            row.insertCell();
            const amountCell = row.insertCell();
            amountCell.className = 'tx-positive';
            amountCell.textContent = `+E${payment.amount}`;
            if (rows.rows.length > 10) rows.deleteRow(-1);
            history.hidden = false;
            emptyHistory.hidden = true;
        }
        row.cells[3].textContent = {
            completed: 'Completed', failed: 'Failed', pending: 'Awaiting confirmation'
        }[payment.status] || 'Unknown';
    }

    async function readPayment() {
        const url = new URL(form.dataset.statusUrl, window.location.origin);
        if (reference) url.searchParams.set('reference', reference);
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 8000);
        try {
            const response = await fetch(url, {cache: 'no-store', signal: controller.signal});
            if (response.status === 401) return {expired: true};
            if (!response.ok) return {};
            return await response.json();
        } finally {
            clearTimeout(timeout);
        }
    }

    async function watchPayment() {
        submit.disabled = !cashIssue;
        retry.hidden = true;
        const deadline = Date.now() + 120000;
        do {
            let data;
            try {
                data = await readPayment();
            } catch (_) {
                data = {};
            }
            if (data.expired) {
                show('Sign in again to check your top-up.', 'error');
                return;
            }
            if (data.payment) {
                const payment = data.payment;
                reference = payment.reference;
                updateWallet(payment);
                if (payment.status === 'completed' || payment.status === 'failed') {
                    const completed = payment.status === 'completed';
                    if (completed) amount.value = '';
                    show(completed ? `Top-up successful. E${payment.amount} was added to your wallet.` :
                        'Top-up failed. Your uMshova wallet was not credited.', completed ? 'success' : 'error');
                    reference = null;
                    submit.disabled = false;
                    return;
                }
                show('Waiting for payment confirmation. If prompted, approve the request on your phone.');
            }
            await new Promise(resolve => setTimeout(resolve, 3000));
        } while (Date.now() < deadline);

        show('Payment is still unconfirmed. Check its status before starting another top-up.');
        retry.hidden = false;
        if (!reference) submit.disabled = false;
    }

    retry.addEventListener('click', () => {
        show('Checking payment status…');
        watchPayment();
    });

    form.addEventListener('submit', async event => {
        event.preventDefault();
        // The fetch wrapper refreshes CSRF tokens for this JavaScript submit.
        event.stopPropagation();
        if (window.WalletIdentity.prompt(cashIssue)) return;
        if (submit.disabled || !form.reportValidity()) return;
        const value = Number(amount.value).toFixed(2);
        if (!window.confirm(`Top up your wallet by E${value}? We’ll send an MTN MoMo approval request to your phone.`)) return;

        submit.disabled = true;
        retry.hidden = true;
        show('Sending the MTN MoMo request…');
        try {
            const response = await fetch(form.action, {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({amount: value})
            });
            if (response.status === 401) {
                show('Sign in again to start a top-up.', 'error');
                return;
            }
            const data = await response.json();
            if (!response.ok && !data.reference) {
                cashIssue = data.cash_issue || null;
                show(data.error || 'The payment could not be started.', 'error');
                submit.disabled = false;
                window.WalletIdentity.prompt(cashIssue);
                return;
            }
            reference = data.reference || null;
            if (response.ok && data.payment_url) {
                window.location.assign(data.payment_url);
                return;
            }
            show(response.ok ? 'Approve the MTN MoMo request on your phone.' : 'Checking the existing top-up…');
        } catch (_) {
            show('The request was interrupted. Checking whether a top-up was created…');
        }
        watchPayment();
    });

    if (reference) {
        show('Checking your pending top-up…');
        watchPayment();
    } else {
        submit.disabled = false;
    }
})();
