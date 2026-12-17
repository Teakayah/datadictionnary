// Route draft events through their own Streamlit fragment. The visible input's
// component handles committed searches through the normal Search fragment.
export default function ({ data, setTriggerValue }) {
    function requestSuggestions(event) {
        if (event.detail.scope === data.scope) {
            setTriggerValue("request", event.detail);
        }
    }
    if (data.requestId !== null) {
        document.dispatchEvent(new CustomEvent("dd:search-suggestions", { detail: data }));
    }
    document.addEventListener("dd:search-draft", requestSuggestions);
    return () => document.removeEventListener("dd:search-draft", requestSuggestions);
}
