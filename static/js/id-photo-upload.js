(() => {
    const form = document.getElementById('idPhotoUpload');
    if (!form) return;

    const front = form.elements.namedItem('id_photo');
    const back = form.elements.namedItem('id_photo_back');
    const status = document.getElementById('idPhotoSizeStatus');
    const submit = document.getElementById('idPhotoSubmit');
    const kibibyte = 1024;
    const mebibyte = kibibyte * kibibyte;
    const limitMiB = Number(form.dataset.maxUploadMib);
    const limitBytes = limitMiB * mebibyte;
    // Leave room for multipart boundaries, file names, and the CSRF field.
    const formOverhead = 2 * kibibyte;

    function formatSize(bytes) {
        return bytes >= mebibyte
            ? `${(bytes / mebibyte).toFixed(2)} MiB`
            : `${(bytes / kibibyte).toFixed(1)} KiB`;
    }

    function updateSize() {
        const frontFile = front.files[0];
        const backFile = back.files[0];
        const total = (frontFile?.size ?? 0) + (backFile?.size ?? 0);
        const tooLarge = total + formOverhead > limitBytes;
        const frontSize = frontFile ? formatSize(frontFile.size) : 'no photo selected';
        const backSize = backFile ? formatSize(backFile.size) : 'no photo selected';
        const sizes = `Front ${frontSize} • Back ${backSize} • Total ${formatSize(total)} of ${limitMiB} MiB`;
        const message = tooLarge
            ? `${sizes}. Choose smaller photos so both files and the form data fit within ${limitMiB} MiB.`
            : sizes;
        if (status.textContent !== message) status.textContent = message;
        status.dataset.overLimit = String(tooLarge);
        submit.disabled = tooLarge;
        return tooLarge;
    }

    form.addEventListener('change', updateSize);
    form.addEventListener('submit', event => {
        if (!updateSize()) return;
        event.preventDefault();
        event.stopPropagation();
    });
    window.addEventListener('pageshow', updateSize);
    updateSize();
})();
