import { useEffect, useRef, useState } from "react";

function useModal(onClose: () => void) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current;
    if (d && !d.open) d.showModal();
    const close = () => onClose();
    d?.addEventListener("close", close);
    return () => d?.removeEventListener("close", close);
  }, [onClose]);
  return ref;
}

export function NewDialog({ templates, onClose, onCreate }: {
  templates: any[]; onClose: () => void; onCreate: (title: string, template: string, file?: string) => void;
}) {
  const ref = useModal(onClose);
  const [title, setTitle] = useState("My network");
  const [template, setTemplate] = useState(templates[0]?.id ?? "");
  const [file, setFile] = useState<string | undefined>();
  const [fileName, setFileName] = useState("");
  return (
    <dialog ref={ref} aria-labelledby="new-title">
      <form method="dialog" onSubmit={e => { e.preventDefault(); onCreate(title, template, file); }}>
        <h2 id="new-title">New design</h2>
        <label>Title <input required maxLength={120} value={title} onChange={e => setTitle(e.target.value)} /></label>
        <fieldset>
          <legend>Start from</legend>
          <label className="radio"><input type="radio" name="tpl" checked={template === ""} onChange={() => setTemplate("")} /> Blank design</label>
          {templates.map(t => (
            <label key={t.id} className="radio">
              <input type="radio" name="tpl" checked={template === t.id} onChange={() => setTemplate(t.id)} />
              <span><b>{t.title}</b>{t.exportable ? "" : " (concept)"}<br /><small>{t.description}</small></span>
            </label>
          ))}
        </fieldset>
        <label>Or import a design file (.json)
          <input type="file" accept="application/json,.json" onChange={async e => {
            const f = e.target.files?.[0];
            if (!f) { setFile(undefined); setFileName(""); return; }
            if (f.size > 2 * 1024 * 1024) { alert("Design files are limited to 2 MiB."); return; }
            setFile(await f.text()); setFileName(f.name);
          }} />
        </label>
        {fileName && <p className="hint">Importing {fileName}; every ID is replaced and the file is checked before anything is saved.</p>}
        <menu>
          <button type="button" onClick={() => ref.current?.close()}>Cancel</button>
          <button className="primary" type="submit">{file ? "Import" : "Create"}</button>
        </menu>
      </form>
    </dialog>
  );
}

const SHORTCUTS: [string, string][] = [
  ["Ctrl/⌘ + S", "Save a new revision"], ["Ctrl/⌘ + Z", "Undo"], ["Ctrl/⌘ + Shift + Z, Ctrl + Y", "Redo"],
  ["Delete / Backspace", "Remove the selected component or relation"], ["F", "Fit the design on screen"],
  ["L", "Switch between canvas and list view"], ["Shift + T", "Tidy the layout"], ["Esc", "Clear selection and highlights"],
  ["?", "Show this help"],
];

export function HelpDialog({ onClose }: { onClose: () => void }) {
  const ref = useModal(onClose);
  return (
    <dialog ref={ref} aria-labelledby="help-title">
      <h2 id="help-title">Keyboard shortcuts</h2>
      <table><tbody>{SHORTCUTS.map(([k, v]) => <tr key={k}><th scope="row"><kbd>{k}</kbd></th><td>{v}</td></tr>)}</tbody></table>
      <p className="hint">Drag from the dot on the right of a card to the left of another to relate them. Drop a resource
        on a container to put it inside. Everything stays on this computer: Architekt makes no cloud calls.</p>
      <menu><button className="primary" onClick={() => ref.current?.close()}>Close</button></menu>
    </dialog>
  );
}
