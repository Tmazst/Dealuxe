const withdrawalDialog = document.getElementById('withdrawalDialog');

if (withdrawalDialog) {
    const openWithdrawal = document.getElementById('openWithdrawalDialog');
    const closeWithdrawal = document.getElementById('closeWithdrawalDialog');
    const submitWithdrawal = document.getElementById('submitWithdrawal');
    const withdrawalStatus = document.getElementById('withdrawalBalanceStatus');
    const withdrawalAmount = document.getElementById('withdrawalAmount');
    let activeBalanceCheck;
    let cashIssue = window.WalletIdentity.read(withdrawalDialog);

    async function showWithdrawal() {
        if (withdrawalDialog.open) return;
        if (window.WalletIdentity.prompt(cashIssue)) return;
        withdrawalDialog.showModal();
        const check = new AbortController();
        activeBalanceCheck = check;
        submitWithdrawal.disabled = true;
        withdrawalStatus.textContent = 'Checking your wallet balance…';
        try {
            const response = await fetch(withdrawalDialog.dataset.statusUrl, {
                credentials: 'same-origin',
                cache: 'no-store',
                signal: check.signal,
            });
            if (!response.ok) throw new Error('Balance check failed');
            const balance = await response.json();
            if (activeBalanceCheck !== check) return;
            cashIssue = balance.cash_issue || null;
            document.getElementById('withdrawalRealBalance').textContent = balance.real_balance;
            document.getElementById('withdrawalEligibleBalance').textContent = balance.withdrawable_balance;
            document.querySelector('[data-withdrawable-summary]').textContent = balance.withdrawable_balance;
            withdrawalAmount.max = (balance.withdrawable_cents / 100).toFixed(2);
            const hasWithdrawableBalance = balance.withdrawable_cents > 0;
            submitWithdrawal.disabled = !hasWithdrawableBalance || Boolean(cashIssue);
            withdrawalStatus.textContent = cashIssue?.message ||
                (hasWithdrawableBalance ? '' : 'You currently have no balance eligible for withdrawal.');
        } catch (error) {
            if (check.signal.aborted || activeBalanceCheck !== check) return;
            withdrawalStatus.textContent = 'The balance could not be refreshed. Close this form and try again.';
        }
    }

    openWithdrawal.addEventListener('click', showWithdrawal);
    closeWithdrawal.addEventListener('click', () => withdrawalDialog.close());
    withdrawalDialog.addEventListener('close', () => {
        activeBalanceCheck?.abort();
        activeBalanceCheck = null;
        openWithdrawal.focus();
    });
    withdrawalDialog.querySelector('form').addEventListener('submit', () => {
        submitWithdrawal.disabled = true;
    });

    if (withdrawalDialog.dataset.autoOpen === 'true' && !cashIssue) {
        showWithdrawal();
    }
}
