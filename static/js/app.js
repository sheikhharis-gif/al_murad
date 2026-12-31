(function () {
    'use strict';

    // Back to top
    var topBtn = document.getElementById('backToTop');
    if (topBtn) {
        window.addEventListener('scroll', function () {
            topBtn.style.display = window.scrollY > 300 ? 'block' : 'none';
        });
        topBtn.addEventListener('click', function () {
            window.scrollTo({ top: 0, behavior: 'smooth' });
        });
    }

    // Generic table search helper
    window.initTableSearch = function (inputId, tableBodyId) {
        var input = document.getElementById(inputId);
        var tbody = document.getElementById(tableBodyId);
        if (!input || !tbody) return;

        input.addEventListener('input', function () {
            var q = input.value.toLowerCase();
            tbody.querySelectorAll('tr').forEach(function (row) {
                row.style.display = row.textContent.toLowerCase().includes(q) ? '' : 'none';
            });
        });
    };

    // Turns any <select class="searchable-select"> into a type-to-search field
    // backed by a native <datalist>. The original <select> stays in the form
    // (hidden) and keeps submitting normally, so no other code has to change.
    function enhanceSearchableSelect(select) {
        if (!select || select.dataset.enhanced) return;
        select.dataset.enhanced = '1';

        var options = Array.prototype.slice.call(select.options);
        var listId = (select.id || 'searchable-' + Math.random().toString(36).slice(2)) + '-options';

        var datalist = document.createElement('datalist');
        datalist.id = listId;
        options.forEach(function (opt) {
            if (!opt.value) return;
            var dOpt = document.createElement('option');
            dOpt.value = opt.textContent;
            datalist.appendChild(dOpt);
        });

        var textInput = document.createElement('input');
        textInput.type = 'text';
        textInput.className = select.className;
        textInput.setAttribute('list', listId);
        textInput.setAttribute('placeholder', 'Type to search...');
        textInput.setAttribute('autocomplete', 'off');

        var selected = options.filter(function (o) { return o.selected && o.value; })[0];
        textInput.value = selected ? selected.textContent : '';

        // The original <select> is what carries autofocus (if this field is
        // meant to be the form's starting field) - but it's about to be
        // hidden below, so the browser's autofocus would land on nothing.
        // Hand focus to the replacement text input instead.
        if (select.hasAttribute('autofocus')) {
            textInput.setAttribute('autofocus', 'autofocus');
            setTimeout(function () { textInput.focus(); }, 0);
        }

        select.style.display = 'none';
        select.insertAdjacentElement('beforebegin', textInput);
        select.insertAdjacentElement('beforebegin', datalist);

        function syncFromText() {
            var match = options.filter(function (o) { return o.textContent === textInput.value; })[0];
            if (match) {
                select.value = match.value;
            } else if (!textInput.value) {
                select.value = '';
            }
            select.dispatchEvent(new Event('change', { bubbles: true }));
        }

        textInput.addEventListener('input', syncFromText);
        textInput.addEventListener('change', syncFromText);
        // One click selects whatever name is already there, so typing
        // immediately replaces it instead of the user having to delete first.
        textInput.addEventListener('focus', function () {
            textInput.select();
        });
    }

    window.enhanceSearchableSelects = function () {
        document.querySelectorAll('select.searchable-select').forEach(enhanceSearchableSelect);
    };

    // Turns a <select class="dropdown-search-select"> into a proper live
    // search dropdown (dark, prefix-matched) - used where a native <datalist>
    // isn't precise/visible enough, e.g. the Route picker in Client Rates.
    // Only options whose text STARTS WITH the typed query are shown (not a
    // "contains anywhere" match), so typing "khi" only surfaces routes
    // starting at KHI, not ones that merely end in KHI.
    function enhanceDropdownSearchSelect(select) {
        if (!select || select.dataset.enhanced) return;
        select.dataset.enhanced = '1';

        var options = Array.prototype.slice.call(select.options).filter(function (o) { return o.value; });

        // Options (all optional, via data- attributes on the <select>):
        //   data-match="contains" - match the typed text anywhere, not just
        //       at the start (e.g. "dry" finds "20FT DRY");
        //   data-theme="light"    - light box/list to sit among normal inputs;
        //   data-empty-text       - text shown when nothing matches.
        var containsMatch = select.dataset.match === 'contains';
        function matchesQuery(opt, q) {
            var texts = [opt.textContent.trim().toUpperCase()];
            if (select.routeSearchCodes && select.routeSearchCodes[opt.value]) {
                texts.push(String(select.routeSearchCodes[opt.value]).toUpperCase());
            }
            return texts.some(function (text) {
                return containsMatch ? text.indexOf(q) > -1 : text.indexOf(q) === 0;
            });
        }

        var wrapper = document.createElement('div');
        wrapper.className = 'dropdown-search-wrapper' + (select.dataset.theme === 'light' ? ' dropdown-search-light' : '');

        var textInput = document.createElement('input');
        textInput.type = 'text';
        textInput.className = 'form-control dropdown-search-input' + (select.classList.contains('form-select-sm') ? ' form-control-sm' : '');
        textInput.setAttribute('placeholder', select.dataset.placeholder || 'Type to search...');
        textInput.setAttribute('autocomplete', 'off');

        var list = document.createElement('div');
        list.className = 'dropdown-search-list';

        var selected = options.filter(function (o) { return o.selected; })[0];
        textInput.value = selected ? selected.textContent.trim() : '';

        if (select.hasAttribute('autofocus')) {
            textInput.setAttribute('autofocus', 'autofocus');
            setTimeout(function () { textInput.focus(); }, 0);
        }

        select.style.display = 'none';
        select.insertAdjacentElement('beforebegin', wrapper);
        wrapper.appendChild(textInput);
        wrapper.appendChild(list);
        wrapper.appendChild(select);

        var activeIndex = -1;

        function availableOptions() {
            return options.filter(function (o) {
                return !o.disabled && (!select.routeOptionAvailable || select.routeOptionAvailable(o.value));
            });
        }

        function renderList() {
            var q = textInput.value.trim().toUpperCase();
            var available = availableOptions();
            var matches = q ? available.filter(function (o) { return matchesQuery(o, q); }) : available;
            list.innerHTML = '';
            activeIndex = -1;
            if (!matches.length) {
                var empty = document.createElement('div');
                empty.className = 'dropdown-search-empty';
                empty.textContent = select.dataset.emptyText || 'No matching route';
                list.appendChild(empty);
            } else {
                matches.forEach(function (opt) {
                    var item = document.createElement('div');
                    item.className = 'dropdown-search-item';
                    item.textContent = opt.textContent.trim();
                    item.dataset.value = opt.value;
                    item.addEventListener('mousedown', function (e) {
                        e.preventDefault();
                        select.value = opt.value;
                        textInput.value = opt.textContent.trim();
                        closeList();
                        select.dispatchEvent(new Event('change', { bubbles: true }));
                    });
                    list.appendChild(item);
                });
            }
            list.classList.add('show');
        }

        function closeList() {
            list.classList.remove('show');
            list.innerHTML = '';
            activeIndex = -1;
        }

        function setActive(idx) {
            var items = list.querySelectorAll('.dropdown-search-item');
            items.forEach(function (el) { el.classList.remove('active'); });
            if (idx >= 0 && idx < items.length) {
                items[idx].classList.add('active');
                items[idx].scrollIntoView({ block: 'nearest' });
            }
            activeIndex = idx;
        }

        // Typing a partial prefix (e.g. "khi-q") and moving on - blurring,
        // tabbing, or hitting Enter without arrowing down to a suggestion -
        // used to leave the raw partial text sitting in the box with nothing
        // actually selected. Commit whatever the text currently prefix-matches
        // so the full route name always ends up in the field.
        function commitBestMatch() {
            var typed = textInput.value.trim();
            if (!typed) {
                select.value = '';
                return;
            }
            var current = options.filter(function (o) { return o.value === select.value; })[0];
            if (current && current.textContent.trim().toUpperCase() === typed.toUpperCase()) {
                textInput.value = current.textContent.trim();
                return;
            }
            var q = typed.toUpperCase();
            var available = availableOptions();
            var match = available.filter(function (o) { return o.textContent.trim().toUpperCase().indexOf(q) === 0; })[0] ||
                available.filter(function (o) { return matchesQuery(o, q); })[0];
            if (match) {
                select.value = match.value;
                textInput.value = match.textContent.trim();
                select.dispatchEvent(new Event('change', { bubbles: true }));
            }
        }

        // Another script setting the hidden <select> (e.g. picking a Vehicle # fills its
        // Vehicle Type) fires 'change' on it - show that choice in the visible box too.
        // Without this the value was set but the box still looked empty.
        select.addEventListener('change', function () {
            var opt = select.options[select.selectedIndex];
            textInput.value = opt && opt.value ? opt.textContent.trim() : '';
        });
        // ...and lock the visible box along with the <select> (skipped by Tab when disabled).
        new MutationObserver(function () {
            textInput.disabled = select.disabled;
        }).observe(select, { attributes: true, attributeFilter: ['disabled'] });
        textInput.disabled = select.disabled;

        textInput.addEventListener('input', function () {
            // Route codes are always uppercase - force it live instead of
            // just at commit time, so the box never shows lowercase while
            // typing. Cursor position is preserved like data-uppercase does.
            var start = textInput.selectionStart, end = textInput.selectionEnd;
            textInput.value = textInput.value.toUpperCase();
            if (start !== null) textInput.setSelectionRange(start, end);

            if (!textInput.value) {
                select.value = '';
                select.dispatchEvent(new Event('change', { bubbles: true }));
            }
            renderList();
        });
        textInput.addEventListener('focus', function () {
            textInput.select();
            renderList();
        });
        textInput.addEventListener('blur', function () {
            commitBestMatch();
            setTimeout(closeList, 150);
        });
        textInput.addEventListener('keydown', function (e) {
            var items = list.querySelectorAll('.dropdown-search-item');
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                if (!items.length) return;
                setActive(Math.min(activeIndex + 1, items.length - 1));
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                if (!items.length) return;
                setActive(Math.max(activeIndex - 1, 0));
            } else if (e.key === 'Enter') {
                if (activeIndex > -1 && items[activeIndex]) {
                    e.preventDefault();
                    items[activeIndex].dispatchEvent(new Event('mousedown'));
                } else {
                    commitBestMatch();
                }
            } else if (e.key === 'Escape') {
                closeList();
            }
        });
    }

    window.enhanceDropdownSearchSelects = function () {
        document.querySelectorAll('select.dropdown-search-select').forEach(enhanceDropdownSearchSelect);
    };

    // A second click on Save while the first click's request is still in flight (slow
    // connection, or just no visible change yet) used to post the same form twice and
    // create a duplicate record. This greys out the Save button the instant the form
    // submits, so a repeat click does nothing until the page itself moves on; a file
    // download doesn't navigate away, so the button re-enables after a few seconds
    // in case the same Download is wanted again. A page's own "nothing is ticked" /
    // similar checks run first (their script block prints before this one) and call
    // preventDefault(), which this skips so the button stays live for a retry.
    window.guardDoubleSubmit = function () {
        document.querySelectorAll('form[method="post" i]:not([data-no-resubmit-guard])').forEach(function (form) {
            form.addEventListener('submit', function (e) {
                if (e.defaultPrevented) return;
                var buttons = form.querySelectorAll('button[type="submit"]:not([disabled]), input[type="submit"]:not([disabled])');
                // Disable them a moment AFTER this event, not during it: the browser builds
                // the form's data right after the submit event, and leaves out a disabled
                // button - so the clicked button's own name/value (save_trips, save_job,
                // action=generate, format=pdf...) never reached the server and pages that
                // tell their Save buttons apart by name saved nothing.
                setTimeout(function () {
                    buttons.forEach(function (btn) {
                        btn.disabled = true;
                        btn.classList.add('disabled');
                        setTimeout(function () { btn.disabled = false; btn.classList.remove('disabled'); }, 3000);
                    });
                }, 0);
            });
        });
    };

    // Turns any <input class="datepicker"> into a typing-friendly date field
    // showing "10-Jan-26" (Flatpickr's altInput), while the real value
    // submitted to the server stays ISO (Y-m-d) so Django's DateField parses
    // it normally. Empty fields default to today's date on load; add
    // data-max-today="1" on a field to cap it at today (e.g. a job date that
    // can't be in the future). flatpickr is bundled locally (static/vendor/)
    // instead of a CDN so it can't go stale behind a caching layer.
    window.enhanceDatepickers = function () {
        if (typeof flatpickr === 'undefined') return;
        document.querySelectorAll('input.datepicker').forEach(function (el) {
            if (el.dataset.fpEnhanced) return;
            el.dataset.fpEnhanced = '1';

            // Wrap the input so a calendar icon can sit inside it - makes it
            // visually obvious this is a date picker, not a plain text box.
            var wrapper = document.createElement('div');
            wrapper.className = 'datepicker-wrapper';
            el.parentNode.insertBefore(wrapper, el);
            wrapper.appendChild(el);

            var opts = {
                dateFormat: 'Y-m-d',
                altInput: true,
                altFormat: 'd-M-y',
                allowInput: true,
                locale: { firstDayOfWeek: 1 },
                // Typed text is read leniently (keypad friendly): "27-Aug-26", "27/08/2026",
                // "27.8.26", "270826", "27082026". Flatpickr's own parser fell back to
                // January for anything but the exact shown format. A typo keeps the old date.
                parseDate: function (datestr) {
                    var current = el._flatpickr && el._flatpickr.selectedDates[0];
                    var s = String(datestr || '').trim();
                    if (s === 'today') { var t = new Date(); t.setHours(0, 0, 0, 0); return t; }
                    var m = s.match(/^(\d{2})(\d{2})(\d{2}|\d{4})$/);
                    if (m) s = m[1] + '-' + m[2] + '-' + m[3];
                    var d = window.parseFlexibleDateTime(s, null);
                    if (d) { d.setHours(0, 0, 0, 0); return d; }
                    return current || undefined;
                },
                onReady: function (selectedDates, dateStr, instance) {
                    var icon = document.createElement('i');
                    icon.className = 'bi bi-calendar3 datepicker-icon';
                    icon.addEventListener('click', function () {
                        instance.open();
                    });
                    wrapper.appendChild(icon);

                    // Typing into a field that already shows a date (e.g.
                    // today's default) inserted new characters into the
                    // middle of the existing text instead of replacing it,
                    // garbling the value and making flatpickr land on the
                    // wrong date. Select the existing text on focus so any
                    // typing cleanly replaces it.
                    // flatpickr hides the original input and builds this
                    // altInput after load, so a plain HTML autofocus attr on
                    // the original element never lands - focus it here instead.
                    if (el.hasAttribute('autofocus')) {
                        setTimeout(function () { instance.altInput.focus(); }, 0);
                    }

                    instance.altInput.addEventListener('focus', function () {
                        instance.altInput.select();
                    });
                },
                // Closing the calendar (date picked, Escape, or click-away)
                // leaves nothing focused, so the next Tab press restarted
                // from the very first focusable element on the page (the
                // navbar logo) instead of continuing in the form. Hand focus
                // to the next real field in the form instead.
                onClose: function (selectedDates, dateStr, instance) {
                    var focusable = Array.prototype.slice.call(
                        document.querySelectorAll('input, select, textarea, button, a[href]')
                    ).filter(function (node) {
                        return node.offsetParent !== null && !node.disabled && node.tabIndex !== -1;
                    });
                    var anchor = instance.altInput || instance.input;
                    var idx = focusable.indexOf(anchor);
                    if (idx > -1 && idx + 1 < focusable.length) {
                        focusable[idx + 1].focus();
                    }
                },
            };
            if (el.dataset.maxToday) opts.maxDate = 'today';
            // data-no-default: an extra/blank formset row (e.g. the always-present empty Fuel
            // Price row on Add Supplier) must stay truly empty - defaulting its date made the
            // row look "filled in" to the server, which then demanded the Product/Price next to
            // it and silently failed to save (the vendor itself had already been created by then).
            if (!el.value && !el.dataset.noDefault) opts.defaultDate = 'today';

            flatpickr(el, opts);
        });
    };

    // Same idea as enhanceDatepickers but for <input class="datetimepicker">
    // date+time fields (Trip Reached/Departed/Arrived/Delivered). Forces
    // 24-hour "23:00" display (time_24hr) - the native type="datetime-local"
    // widget's AM/PM-vs-24hr display is fixed by the browser's own UI
    // language and can't be forced from the page. clickOpens:false keeps the
    // calendar/time popup from opening just from focusing or typing in the
    // field - people type the value in directly like they could with the
    // native widget; the clock icon still opens the picker for anyone who
    // wants to click through it instead.
    // Reads whatever date/time people type into a Trip date-time box, so the
    // calendar is never required: "27-Aug-26 07:00", "27/08/2026 7:00",
    // "27.8.26 1930", "27-8 7pm", "2026-08-27 07:00" all work. Year left out =
    // current year; time left out = keep the box's current time. Returns null
    // if it can't be read.
    var MONTHS = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'];
    window.parseFlexibleDateTime = function (text, fallback) {
        var str = String(text || '').trim();
        var y, mo, d, h, mi, ampm, m;
        if ((m = str.match(/^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T]+(\d{1,2})(?:[:.]?(\d{2}))?)?$/))) {
            y = +m[1]; mo = +m[2]; d = +m[3]; h = m[4]; mi = m[5];
        } else if ((m = str.match(/^(\d{1,2})[\s\-\/.]+([a-z]{3,}|\d{1,2})(?:[\s\-\/.,]+(\d{4}|\d{2}))?(?:[\s,]+(\d{1,2})(?:[:.]?(\d{2}))?\s*(am|pm)?)?$/i))) {
            d = +m[1];
            mo = /^\d+$/.test(m[2]) ? +m[2] : MONTHS.indexOf(m[2].slice(0, 3).toLowerCase()) + 1;
            y = m[3] ? +m[3] : new Date().getFullYear();
            if (y < 100) y += 2000;
            h = m[4]; mi = m[5]; ampm = m[6];
        } else {
            return null;
        }
        if (h === undefined) {
            h = fallback ? fallback.getHours() : 0;
            mi = fallback ? fallback.getMinutes() : 0;
        } else {
            h = +h; mi = mi ? +mi : 0;
            if (ampm) {
                ampm = ampm.toLowerCase();
                if (ampm === 'pm' && h < 12) h += 12;
                if (ampm === 'am' && h === 12) h = 0;
            }
        }
        if (!mo || mo > 12 || h > 23 || mi > 59) return null;
        var date = new Date(y, mo - 1, d, h, mi);
        return date.getDate() === d && date.getMonth() === mo - 1 ? date : null;
    };

    window.formatIsoMinute = function (date) {
        function pad(n) { return String(n).padStart(2, '0'); }
        return date.getFullYear() + '-' + pad(date.getMonth() + 1) + '-' + pad(date.getDate()) +
            ' ' + pad(date.getHours()) + ':' + pad(date.getMinutes());
    };

    window.enhanceDatetimepickers = function () {
        if (typeof flatpickr === 'undefined') return;
        document.querySelectorAll('input.datetimepicker').forEach(function (el) {
            if (el.dataset.fpEnhanced) return;
            el.dataset.fpEnhanced = '1';

            var wrapper = document.createElement('div');
            wrapper.className = 'datepicker-wrapper';
            el.parentNode.insertBefore(wrapper, el);
            wrapper.appendChild(el);

            var opts = {
                dateFormat: 'Y-m-d H:i',
                altInput: true,
                altFormat: 'd-M-y H:i',
                enableTime: true,
                time_24hr: true,
                allowInput: true,
                clickOpens: false,
                locale: { firstDayOfWeek: 1 },
                // Typed text is read leniently (see parseFlexibleDateTime); a
                // typo keeps the previous value instead of wiping the box.
                parseDate: function (datestr) {
                    var current = el._flatpickr && el._flatpickr.selectedDates[0];
                    return window.parseFlexibleDateTime(datestr, current) || current || undefined;
                },
                onReady: function (selectedDates, dateStr, instance) {
                    var icon = document.createElement('i');
                    icon.className = 'bi bi-clock datepicker-icon';
                    icon.addEventListener('click', function () {
                        instance.open();
                    });
                    wrapper.appendChild(icon);

                    instance.altInput.addEventListener('focus', function () {
                        instance.altInput.select();
                    });
                },
                onClose: function (selectedDates, dateStr, instance) {
                    var focusable = Array.prototype.slice.call(
                        document.querySelectorAll('input, select, textarea, button, a[href]')
                    ).filter(function (node) {
                        return node.offsetParent !== null && !node.disabled && node.tabIndex !== -1;
                    });
                    var anchor = instance.altInput || instance.input;
                    var idx = focusable.indexOf(anchor);
                    if (idx > -1 && idx + 1 < focusable.length) {
                        focusable[idx + 1].focus();
                    }
                },
            };

            flatpickr(el, opts);
        });
    };

    // Any <input data-uppercase> / <textarea data-uppercase> uppercases what
    // the user types live, instead of only on save - cursor position is
    // preserved so typing in the middle of a value doesn't jump to the end.
    window.enhanceUppercaseInputs = function () {
        document.querySelectorAll('[data-uppercase]').forEach(function (el) {
            if (el.dataset.ucEnhanced) return;
            el.dataset.ucEnhanced = '1';
            el.addEventListener('input', function () {
                var start = el.selectionStart, end = el.selectionEnd;
                el.value = el.value.toUpperCase();
                if (start !== null) el.setSelectionRange(start, end);
            });
        });
    };

    // Same idea, lowercased - email fields (data-lowercase), so an address
    // doesn't end up typed as all caps.
    window.enhanceLowercaseInputs = function () {
        document.querySelectorAll('[data-lowercase]').forEach(function (el) {
            if (el.dataset.lcEnhanced) return;
            el.dataset.lcEnhanced = '1';
            el.addEventListener('input', function () {
                var start = el.selectionStart, end = el.selectionEnd;
                el.value = el.value.toLowerCase();
                if (start !== null) el.setSelectionRange(start, end);
            });
        });
    };

    // <input data-letters-only> (a Point of Contact's name) drops any digit as
    // it's typed - a phone number pasted into the name box by mistake no
    // longer saves silently.
    window.enhanceLettersOnlyInputs = function () {
        document.querySelectorAll('[data-letters-only]').forEach(function (el) {
            if (el.dataset.loEnhanced) return;
            el.dataset.loEnhanced = '1';
            el.addEventListener('input', function () {
                var start = el.selectionStart;
                var cleaned = el.value.replace(/[0-9]/g, '');
                if (cleaned !== el.value) start -= (el.value.length - cleaned.length);
                el.value = cleaned;
                if (start !== null) el.setSelectionRange(start, start);
            });
        });
    };

    // <input data-digits-only> (a Point of Contact's phone) drops any letter
    // as it's typed - digits, spaces and + - ( ) still work for a formatted number.
    window.enhanceDigitsOnlyInputs = function () {
        document.querySelectorAll('[data-digits-only]').forEach(function (el) {
            if (el.dataset.doEnhanced) return;
            el.dataset.doEnhanced = '1';
            el.addEventListener('input', function () {
                var start = el.selectionStart;
                var cleaned = el.value.replace(/[a-zA-Z]/g, '');
                if (cleaned !== el.value) start -= (el.value.length - cleaned.length);
                el.value = cleaned;
                if (start !== null) el.setSelectionRange(start, start);
            });
        });
    };

    // Navbar "Open Trip # / Job #" box: as you type, lists matching trips/jobs
    // (partial number, vehicle number or bilty); arrow keys + Enter or a click
    // opens one. Enter with nothing highlighted opens the exact number typed.
    window.enhanceQuickOpen = function () {
        var form = document.querySelector('form.quick-open');
        if (!form || form.dataset.qoEnhanced) return;
        form.dataset.qoEnhanced = '1';
        var input = form.querySelector('input[name="no"]');
        var type = form.querySelector('select[name="type"]');
        var list = form.querySelector('.quick-open-list');
        var timer = null, seq = 0, active = -1;

        function hide() { list.classList.add('d-none'); active = -1; }
        function items() { return list.querySelectorAll('a'); }
        function highlight(i) {
            var links = items();
            links.forEach(function (a) { a.classList.remove('active'); });
            if (i >= 0 && i < links.length) { links[i].classList.add('active'); links[i].scrollIntoView({ block: 'nearest' }); }
            active = i;
        }
        function render(results) {
            list.innerHTML = '';
            if (!results.length) {
                var empty = document.createElement('div');
                empty.className = 'qo-empty';
                empty.textContent = 'No match';
                list.appendChild(empty);
            }
            results.forEach(function (r) {
                var a = document.createElement('a');
                a.href = r.url;
                var t = document.createElement('div'); t.className = 'fw-semibold'; t.textContent = r.title;
                var sub = document.createElement('div'); sub.className = 'qo-sub'; sub.textContent = r.sub;
                a.appendChild(t); a.appendChild(sub);
                list.appendChild(a);
            });
            list.classList.remove('d-none');
            active = -1;
        }
        function search() {
            var q = input.value.trim();
            if (!q) { hide(); return; }
            var mine = ++seq;
            fetch(form.dataset.suggestUrl + '?type=' + encodeURIComponent(type.value) + '&q=' + encodeURIComponent(q), { credentials: 'same-origin' })
                .then(function (r) { return r.json(); })
                .then(function (data) { if (mine === seq) render(data.results || []); })
                .catch(hide);
        }

        input.addEventListener('input', function () { clearTimeout(timer); timer = setTimeout(search, 200); });
        input.addEventListener('focus', function () { if (input.value.trim()) search(); });
        type.addEventListener('change', function () { if (input.value.trim()) search(); input.focus(); });
        input.addEventListener('keydown', function (e) {
            var n = items().length;
            if (e.key === 'ArrowDown' && n) { e.preventDefault(); highlight((active + 1) % n); }
            else if (e.key === 'ArrowUp' && n) { e.preventDefault(); highlight(active <= 0 ? n - 1 : active - 1); }
            else if (e.key === 'Escape') { hide(); }
            else if (e.key === 'Enter' && active >= 0) { e.preventDefault(); markNewTab(); window.location.href = items()[active].href; }
        });
        // a trip / job opened from this search gets its own page tab (the page you were on stays open)
        function markNewTab() {
            try { sessionStorage.setItem('amTabIntent', JSON.stringify({ kind: 'new', id: '', at: Date.now() })); } catch (err) { /* storage blocked */ }
        }
        form.addEventListener('submit', markNewTab);
        list.addEventListener('click', function (e) { if (e.target.closest('a')) markNewTab(); });
        document.addEventListener('click', function (e) { if (!form.contains(e.target)) hide(); });
    };

    // No drag & drop of text between fields: dragging selected text out of one box (e.g. the Route)
    // into another (Client, Bilty #) moved/changed the data by accident. Typing and copy/paste
    // are unaffected; file inputs keep working.
    function isTextField(t) {
        return t && t.closest && t.closest('input:not([type=file]), textarea, select, .dropdown-search-select, [contenteditable]');
    }
    ['dragstart', 'dragover', 'dragenter', 'drop'].forEach(function (ev) {
        document.addEventListener(ev, function (e) {
            if (isTextField(e.target)) { e.preventDefault(); if (ev === 'drop') e.stopPropagation(); }
        }, true);
    });

    document.addEventListener('DOMContentLoaded', window.enhanceSearchableSelects);
    document.addEventListener('DOMContentLoaded', window.enhanceQuickOpen);
    document.addEventListener('DOMContentLoaded', window.enhanceDropdownSearchSelects);
    document.addEventListener('DOMContentLoaded', window.enhanceDatepickers);
    document.addEventListener('DOMContentLoaded', window.enhanceDatetimepickers);
    document.addEventListener('DOMContentLoaded', window.enhanceUppercaseInputs);
    document.addEventListener('DOMContentLoaded', window.enhanceLowercaseInputs);
    document.addEventListener('DOMContentLoaded', window.enhanceLettersOnlyInputs);
    document.addEventListener('DOMContentLoaded', window.enhanceDigitsOnlyInputs);
    document.addEventListener('DOMContentLoaded', window.guardDoubleSubmit);
})();
