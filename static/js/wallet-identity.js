window.WalletIdentity = {
    read(element) {
        return JSON.parse(element.dataset.cashIssue || 'null');
    },

    prompt(issue) {
        if (!issue) return false;
        if (!issue.profile_field) {
            window.alert(issue.message);
            return true;
        }
        if (window.confirm(issue.message + '\n\nUpdate your profile now?')) {
            const field = document.getElementById(issue.profile_field);
            if (field) {
                field.focus({preventScroll: true});
                field.scrollIntoView({block: 'center'});
            }
        }
        return true;
    },
};
