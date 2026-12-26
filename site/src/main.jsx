import React, { useState } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowRight,
  ArrowUpRight,
  Check,
  Copy,
  SlidersHorizontal,
  ChevronDown,
  Activity,
  Layers,
  ScanLine,
  ChartNoAxesCombined,
  FileInput,
  Keyboard,
  BookOpen,
  Menu,
  X,
  Command,
  CircleHelp,
} from "lucide-react";
import "./style.css";
import { ProductOverview } from "./overview";

const launchCommand = "hxscope serve --project demo_protein.hdxproj";

function BrandName() {
  return (
    <span className="brand-name">
      <span className="brand-hx">HX</span>
      <span className="brand-scope">Scope</span>
    </span>
  );
}
function Logo() {
  return (
    <a className="logo" href="#" aria-label="HXScope home">
      <svg viewBox="0 0 36 36" aria-hidden="true">
        <path d="M3 27H7L10 18L13 27H16L19 8L22 27H25L28 15L31 27H33" />
      </svg>
      <BrandName />
    </a>
  );
}
function CopyButton({ text, label = "Copy" }) {
  const [status, setStatus] = useState("");
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setStatus("Copied");
    } catch {
      setStatus("Select text to copy");
    }
    setTimeout(() => setStatus(""), 2500);
  }
  return (
    <button className="copy" onClick={copy} aria-label={`Copy ${label}`}>
      <span aria-live="polite">{status || label}</span>
      {status === "Copied" ? <Check size={14} /> : <Copy size={14} />}
    </button>
  );
}
const features = [
  [
    ScanLine,
    "Your spectra, in context.",
    "Inspect chromatograms, isotope envelopes, and fit quality together. Adjust retention windows and mask interfering peaks directly in the analysis workspace.",
    "Interactive spectral review",
  ],
  [
    Layers,
    "The right fit for your data.",
    "Choose unimodal, bimodal, NNLS, or centroid fits. Review profile peak deconvolution and explore optional PFNet predictions when you need them.",
    "Flexible envelope fitting",
  ],
  [
    SlidersHorizontal,
    "Focus on what needs a look.",
    "Filter peptides by confidence, state, charge, or residue range. Keep review progress separate from automated quality scores.",
    "Peptide-level quality control",
  ],
  [
    Keyboard,
    "Stay in your review flow.",
    "Move through peptides, assign quality, and mark each review with a keystroke. Sync retention windows and masks, or undo a manual edit.",
    "Keyboard-first curation",
  ],
  [
    ChartNoAxesCombined,
    "See exchange over time.",
    "Compare uptake across labeling times and states. Switch between deuterium count and percent uptake, with linear or logarithmic time scales.",
    "Connected uptake analysis",
  ],
  [
    FileInput,
    "Open formats. Connected work.",
    "Start from mzML, mzXML, or an existing HXMS file. Bring your own peptide table and export curated results as HXMS v1.0 or CSV.",
    "Import and export",
  ],
];
function App() {
  const [menu, setMenu] = useState(false);
  return (
    <>
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <header>
        <div className="nav-wrap">
          <Logo />
          <nav className={menu ? "open" : ""} aria-label="Main navigation">
            <a href="#features" onClick={() => setMenu(false)}>
              Features
            </a>
            <a href="#workflow" onClick={() => setMenu(false)}>
              Workflow
            </a>
            <a href="#getting-started" onClick={() => setMenu(false)}>
              Documentation <ArrowUpRight size={12} />
            </a>
          </nav>
          <a className="nav-cta" href="#getting-started">
            Get started <ArrowUpRight size={14} />
          </a>
          <button
            className="mobile-menu"
            aria-label={menu ? "Close navigation" : "Open navigation"}
            aria-expanded={menu}
            onClick={() => setMenu(!menu)}
          >
            {menu ? <X size={20} /> : <Menu size={20} />}
          </button>
        </div>
      </header>
      <main id="main">
        <section className="hero">
          <div className="hero-glow" />
          <div className="eyebrow">
            <span className="live-dot" /> OPEN-SOURCE HX-MS ANALYSIS{" "}
            <span className="eyebrow-line" /> BUILT FOR DISCOVERY
          </div>
          <h1>
            See the signal.
            <br />
            <span>Understand the exchange.</span>
          </h1>
          <p className="hero-description">
            From raw spectra to confident insights.
            <br className="mobile-break" /> Explore, curate, and review your
            <br className="desktop-break" /> hydrogen–deuterium exchange data in
            one connected workspace.
          </p>
          <div className="hero-actions">
            <a className="button primary" href="#getting-started">
              Get started with HXScope <ArrowRight size={16} />
            </a>
            <a className="button secondary" href="#preview">
              <Activity size={16} /> Explore the workspace
            </a>
          </div>
          <div className="hero-note">
            <span>Open formats</span>
            <i />
            <span>Local analysis</span>
            <i />
            <span>Researcher in control</span>
          </div>
        </section>
        <section
          id="preview"
          className="preview-section container"
          aria-label="Interactive product preview"
        >
          <ProductOverview />
          <div className="preview-caption">
            <span>Uptake, chromatograms, and envelopes in one view.</span>
            <p>
              Pick a peptide, switch between Apo and Bound, explore the Uptake
              Grid, or open the full live demo for complete curation controls.
            </p>
          </div>
        </section>
        <section className="formats container">
          <p>MADE FOR THE DATA YOU ALREADY HAVE</p>
          <div>
            <span>.mzML</span>
            <span>.mzXML</span>
            <span>.hxms</span>
            <span>CSV / TSV</span>
            <span>Excel</span>
          </div>
        </section>
        <section id="features" className="section container">
          <div className="section-label">
            01 <span>THE TOOLKIT</span>
          </div>
          <div className="section-intro">
            <h2>
              Less friction.
              <br />
              <span>More understanding.</span>
            </h2>
            <p>
              The details matter in HX-MS.
              <br />
              Keep the evidence close and the tools
              <br className="desktop-break" /> you need closer.
            </p>
          </div>
          <div className="feature-grid">
            {features.map(([Icon, title, body, label]) => (
              <article className="feature" key={title}>
                <div className="feature-icon">
                  <Icon size={21} />
                </div>
                <span className="feature-label">{label}</span>
                <h3>{title}</h3>
                <p>{body}</p>
                {Icon === Keyboard && (
                  <div className="keys">
                    <kbd>J</kbd>
                    <kbd>K</kbd>
                    <span>navigate</span>
                    <kbd>V</kbd>
                    <span>review</span>
                    <kbd>⌘ Z</kbd>
                    <span>undo</span>
                  </div>
                )}
              </article>
            ))}
          </div>
        </section>
        <section id="workflow" className="section workflow container">
          <div className="section-label">
            02 <span>FROM SPECTRA TO INSIGHT</span>
          </div>
          <h2>
            A clear path through
            <br />
            <span>complex data.</span>
          </h2>
          <div className="steps">
            {[
              [
                "Bring your experiment.",
                "Import a peptide table and your acquisitions, or pick up from an existing HXMS file.",
                ".mzML + peptide table",
              ],
              [
                "Review the evidence.",
                "Inspect each timepoint, refine fits, and curate quality with the full spectral context.",
                "XIC → Envelope → Quality",
              ],
              [
                "Take your results further.",
                "Export curated envelopes and uptake values in interoperable formats for downstream analysis.",
                "HXMS v1.0 / CSV",
              ],
            ].map(([title, body, code], i) => (
              <article key={title}>
                <span className="step-number">0{i + 1}</span>
                <h3>{title}</h3>
                <p>{body}</p>
                <code>
                  {code}
                  <ArrowUpRight size={14} />
                </code>
              </article>
            ))}
          </div>
        </section>
        <section
          id="getting-started"
          className="section getting-started container"
        >
          <div>
            <div className="section-label">
              03 <span>GET STARTED</span>
            </div>
            <h2>
              Your next experiment.
              <br />
              <span>A clearer perspective.</span>
            </h2>
            <p>
              Run HXScope locally in your browser.
              <br />
              Start with a synthetic demo, then bring your own data.
            </p>
            <a
              className="text-link"
              href="./guide.md"
              target="_blank"
              rel="noreferrer"
            >
              <BookOpen size={16} /> Read the setup guide{" "}
              <ArrowUpRight size={14} />
            </a>
          </div>
          <div className="terminal">
            <div className="terminal-head">
              <span>
                <Command size={14} /> QUICK START
              </span>
              <span>From the HXScope repository</span>
            </div>
            <div className="terminal-body">
              <p># Build the analysis interface</p>
              <code>cd frontend && npm install && npm run build</code>
              <p># Install the Python backend</p>
              <code>
                cd ../backend
                <br />
                uv venv
                <br />
                uv pip install -e .<br />
                source .venv/bin/activate
              </code>
              <p># Create an example project</p>
              <code>hxscope demo -o demo_protein.hdxproj</code>
              <p># Open the workspace</p>
              <div className="command-line">
                <code>{launchCommand}</code>
                <CopyButton text={launchCommand} />
              </div>
            </div>
            <div className="terminal-foot">
              <span className="live-dot" /> Open http://127.0.0.1:8765 in your
              browser
            </div>
          </div>
        </section>
        <section className="faq container">
          <div className="section-label">
            <CircleHelp size={14} />
            <span>A FEW THINGS TO KNOW</span>
          </div>
          {[
            [
              "What is HXScope?",
              "HXScope is an open-source, interactive studio for hydrogen–deuterium exchange mass spectrometry (HX-MS). It brings spectral analysis, peak curation, isotope envelope review, and uptake plots into one workspace.",
            ],
            [
              "Does this page analyze my data?",
              "No. This preview highlights HXScope's core workspace using a synthetic Apo and Bound comparison across three representative timepoints (1s, 100s, 1ks) plus the Uptake Grid. Click Open full demo for all 22 acquisitions, full curation controls, live RT reintegration, and refitting, or install HXScope locally for your own data and PFNet.",
            ],
            [
              "Which file formats can I use?",
              "HXScope reads mzML and mzXML acquisitions, imports HXMS v1.0 projects, and accepts CSV, TSV, TXT, or Excel peptide lists with configurable column mapping. Curated results can be exported as HXMS v1.0 and CSV.",
            ],
          ].map(([q, a]) => (
            <details key={q}>
              <summary>
                {q}
                <ChevronDown size={16} />
              </summary>
              <p>{a}</p>
            </details>
          ))}
        </section>
      </main>
      <footer className="container">
        <Logo />
        <span>A closer look at protein dynamics.</span>
        <a href="#getting-started">
          Documentation <ArrowUpRight size={13} />
        </a>
        <span className="copyright">© {new Date().getFullYear()} HXScope</span>
      </footer>
    </>
  );
}
createRoot(document.getElementById("root")).render(<App />);
