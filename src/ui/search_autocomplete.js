export default function ({ parentElement, data, setTriggerValue }) {
    const root = parentElement.querySelector(".dd-catalog-search");
    const input = root.querySelector("input");
    const list = root.querySelector("ul");
    const clear = root.querySelector("button");
    const state = (root.searchState ??= {
        sequence: 0,
        active: -1,
        options: [],
    });

    function closeSuggestions() {
        clearTimeout(state.timer);
        state.sequence += 1;
        showOptions([]);
    }

    function showOptions(options) {
        state.options = options;
        state.active = -1;
        list.replaceChildren();
        input.removeAttribute("aria-activedescendant");
        for (const [index, table] of options.entries()) {
            const option = document.createElement("li");
            option.id = `dd-catalog-option-${index}`;
            option.setAttribute("role", "option");
            option.setAttribute("aria-selected", "false");
            option.textContent = table.full_name;
            option.title = table.full_name;
            option.onmousedown = (event) => event.preventDefault();
            option.onclick = () => submit(table.full_name, "select");
            list.append(option);
        }
        list.hidden = !options.length;
        input.setAttribute("aria-expanded", String(!list.hidden));
    }

    function submit(value, action) {
        closeSuggestions();
        input.value = value;
        clear.hidden = !value;
        state.submitted = state.sequence;
        setTriggerValue("request", { action, value, id: state.sequence });
    }

    function requestSuggestions() {
        closeSuggestions();
        clear.hidden = !input.value;
        const value = input.value.trim();
        if (!value) return;
        const id = state.sequence;
        state.timer = setTimeout(() => document.dispatchEvent(new CustomEvent("dd:search-draft", {
            detail: { scope: data.scope, action: "suggest", value, id },
        })), 180);
    }

    input.setAttribute("aria-label", data.label);
    input.placeholder = data.placeholder;
    clear.setAttribute("aria-label", data.clearLabel);
    clear.title = data.clearLabel;
    list.setAttribute("aria-label", data.label);
    if (state.serverValue !== data.value || (data.requestId !== null && data.requestId === state.submitted)) {
        state.serverValue = data.value;
        input.value = data.value;
        closeSuggestions();
    }
    clear.hidden = !input.value;
    showOptions([]);

    input.oninput = (event) => {
        if (!event.isComposing) requestSuggestions();
    };
    input.oncompositionend = requestSuggestions;
    input.onblur = closeSuggestions;
    input.onkeydown = (event) => {
        if (event.isComposing || event.keyCode === 229) return;
        if (event.key === "Enter") {
            event.preventDefault();
            const active = state.options[state.active];
            if (active) submit(active.full_name, "select");
            else submit(input.value.trim(), "submit");
        } else if (event.key === "Escape") {
            closeSuggestions();
        } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            const count = state.options.length;
            if (!count) {
                requestSuggestions();
                return;
            }
            const step = event.key === "ArrowDown" ? 1 : -1;
            if (state.active === -1) state.active = step === 1 ? 0 : count - 1;
            else state.active = (state.active + step + count) % count;
            for (const [index, option] of Array.from(list.children).entries()) {
                option.setAttribute("aria-selected", String(index === state.active));
            }
            const active = list.children[state.active];
            input.setAttribute("aria-activedescendant", active.id);
            active.scrollIntoView({ block: "nearest" });
        }
    };
    clear.onmousedown = (event) => event.preventDefault();
    clear.onclick = () => {
        input.focus();
        submit("", "submit");
    };

    function focusSearch(event) {
        if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "k"
            || document.querySelector('[role="dialog"], dialog[open]')) return;
        event.preventDefault();
        event.stopPropagation();
        input.focus();
    }
    function receiveSuggestions(event) {
        const response = event.detail;
        if (response.scope === data.scope && response.requestId === state.sequence
            && document.activeElement === input) {
            showOptions(response.suggestions);
        }
    }
    document.addEventListener("keydown", focusSearch, true);
    document.addEventListener("dd:search-suggestions", receiveSuggestions);
    return () => {
        document.removeEventListener("keydown", focusSearch, true);
        document.removeEventListener("dd:search-suggestions", receiveSuggestions);
    };
}
