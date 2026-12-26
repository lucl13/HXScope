import React, { useState } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowRight,
  ArrowUpRight,
  Check,
  Copy,
  ChevronDown,
  Activity,
  Layers,
  ScanLine,
  ChartNoAxesCombined,
  FileCode2,
  Keyboard,
  Sparkles,
  BookOpen,
  Menu,
  X,
  Command,
  CircleHelp,
} from "lucide-react";
import "./style.css";
import { ProductOverview } from "./overview";

const quickStartCommands = [
  "pip install hxscope",
  "hxscope serve --demo --open",
].join("\n");

function BrandName() {
  return (
    <span className="brand-name">
      <span className="brand-hx">HX</span>
      <span className="brand-scope">Scope</span>
    </span>
  );
}

function GitHubIcon({ size = 17 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden="true"
    >
      <path d="M12 2a10 10 0 0 0-3.16 19.49c.5.09.68-.22.68-.48v-1.7c-2.78.6-3.37-1.34-3.37-1.34-.45-1.16-1.11-1.47-1.11-1.47-.91-.62.07-.6.07-.6 1 .07 1.53 1.03 1.53 1.03.89 1.53 2.34 1.09 2.91.83.09-.65.35-1.09.63-1.34-2.22-.25-4.55-1.11-4.55-4.94 0-1.09.39-1.98 1.03-2.68-.1-.25-.45-1.27.1-2.65 0 0 .84-.27 2.75 1.02a9.5 9.5 0 0 1 5 0c1.91-1.29 2.75-1.02 2.75-1.02.55 1.38.2 2.4.1 2.65.64.7 1.03 1.59 1.03 2.68 0 3.84-2.34 4.68-4.57 4.93.36.31.68.92.68 1.85v2.74c0 .27.18.58.69.48A10 10 0 0 0 12 2Z" />
    </svg>
  );
}

function Logo() {
  return (
    <a className="logo" href="#" aria-label="HXScope home">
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
      setStatus("Copy failed");
    }
    setTimeout(() => setStatus(""), 2200);
  }
  return (
    <button className="copy" onClick={copy} aria-label={`Copy ${label}`}>
      <span aria-live="polite">{status || label}</span>
      {status === "Copied" ? <Check size={13} /> : <Copy size={13} />}
    </button>
  );
}

const capabilities = [
  [
    Layers,
    "Spectral Engine",
    "Profile peak deconvolution",
    "Extract clean isotopic envelopes straight from raw MS1 profile spectra, updating live as you adjust retention windows.",
  ],
  [
    ScanLine,
    "Curation",
    "XIC, envelope, and status",
    "Inspect chromatograms, isotope fits, and quality side by side. Click any peak to mask co-eluting interference.",
  ],
  [
    ChartNoAxesCombined,
    "Uptake",
    "Raw uptake and Uptake Grid",
    "Compare exchange curves across states and labeling times, or scan the entire protein at once in Uptake Grid.",
  ],
  [
    Keyboard,
    "Workflow",
    "Keyboard-first review",
    "Move through peptides, mark reviews, and assign quality with a keystroke — with instant sync and undo.",
  ],
  [
    FileCode2,
    "Interop",
    "Open HXMS format",
    "Work natively with mzML, mzXML, and HXMS format files — open existing projects and export curated spectra directly.",
  ],
  [
    Sparkles,
    "Modeling",
    "On-demand PFNet overlay",
    "Run PFNet to infer residue-level protection factors, then overlay predicted uptake curves and reconstructed isotope envelopes.",
  ],
];

const workflowSteps = [
  [
    "01",
    "Import",
    "Start from open MS acquisitions and a peptide list, or open an existing HXMS format file directly.",
    "mzML · mzXML · .hxms",
  ],
  [
    "02",
    "Curate",
    "Refine retention windows, mask interfering peaks, switch fit modes, and review quality with keyboard shortcuts.",
    "XIC → Envelope → QC",
  ],
  [
    "03",
    "Export",
    "Export curated deuterium uptake, fine-structure envelopes in the HXMS format, and publication-ready grid figures.",
    "HXMS format · PNG",
  ],
];

const faqs = [
  [
    "What is HXScope?",
    "HXScope is an open-source, interactive studio for hydrogen–deuterium exchange mass spectrometry (HX-MS). It brings peak curation, isotope envelope fitting, and uptake review into one local workspace.",
  ],
  [
    "What is the difference between the preview and the full demo?",
    "The homepage preview is a concise snapshot of a synthetic Apo and Bound comparison across three timepoints. Opening the full demo launches the full HXScope workspace directly in your browser on a curated 16-peptide Bruker Q-TOF GR1 dataset — with Uptake Grid, precomputed PFNet overlays, interactive peak masking, QC, review tracking, and CSV/HXMS/PNG export. Install locally via pip for live RT window re-deconvolution from raw MS1 profiles.",
  ],
  [
    "Which mass spectrometry formats are supported?",
    "HXScope natively reads open .mzML and .mzXML acquisitions as well as standard HXMS format (.hxms) files. Vendor formats such as Bruker .d and Thermo .raw convert directly to .mzML or .mzXML via ProteoWizard msconvert.",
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
              Quick Start
            </a>
            <a
              href="./demo.html"
              target="_blank"
              rel="noreferrer"
              onClick={() => setMenu(false)}
            >
              Live Demo <ArrowUpRight size={12} />
            </a>
          </nav>
          <div className="nav-actions">
            <a
              className="nav-github"
              href="https://github.com/lucl13/HXScope"
              target="_blank"
              rel="noreferrer"
              aria-label="View HXScope on GitHub"
              title="View source on GitHub"
            >
              <GitHubIcon size={17} />
              <span>GitHub</span>
            </a>
            <a className="nav-cta" href="#getting-started">
              Get started <ArrowUpRight size={14} />
            </a>
          </div>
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
              Grid, or open the full live demo with real GR1 spectra.
            </p>
          </div>
        </section>

        <section className="formats container">
          <p>BUILT FOR MASS SPECTROMETRY WORKFLOWS</p>
          <div>
            <span>.mzML</span>
            <span>.mzXML</span>
            <span>.hxms</span>
            <span>.raw</span>
            <span>.d</span>
          </div>
        </section>

        <section id="features" className="section container">
          <div className="section-label">
            01 <span>CAPABILITIES</span>
          </div>
          <div className="section-intro">
            <h2>
              Built for real spectra.
              <br />
              <span>Every detail stays inspectable.</span>
            </h2>
            <p>
              Clean peak extraction, transparent quality control, and fast
              curation — keeping the spectra right in front of you.
            </p>
          </div>
          <div className="feature-grid">
            {capabilities.map(([Icon, label, title, body]) => (
              <article className="feature" key={title}>
                <div className="feature-head">
                  <span className="feature-icon">
                    <Icon size={17} />
                  </span>
                  <span className="feature-label">{label}</span>
                </div>
                <h3>{title}</h3>
                <p>{body}</p>
                {Icon === Keyboard && (
                  <div className="keys">
                    <kbd>J</kbd>
                    <kbd>K</kbd>
                    <span>peptide</span>
                    <kbd>V</kbd>
                    <span>review</span>
                    <kbd>1–3</kbd>
                    <span>QC</span>
                    <kbd>⌘Z</kbd>
                    <span>undo</span>
                  </div>
                )}
              </article>
            ))}
          </div>
        </section>

        <section id="workflow" className="section workflow container">
          <div className="section-label">
            02 <span>WORKFLOW</span>
          </div>
          <div className="workflow-head">
            <h2>
              From acquisitions to{" "}
              <span>curated exchange data.</span>
            </h2>
          </div>
          <div className="steps">
            {workflowSteps.map(([num, title, body, badge]) => (
              <article className="step-card" key={num}>
                <div className="step-top">
                  <span className="step-number">{num}</span>
                  <span className="step-badge">{badge}</span>
                </div>
                <h3>{title}</h3>
                <p>{body}</p>
              </article>
            ))}
          </div>
        </section>

        <section
          id="getting-started"
          className="section getting-started container"
        >
          <div className="gs-copy">
            <div className="section-label">
              03 <span>QUICK START</span>
            </div>
            <h2>
              Install with pip.
              <br />
              <span>Open in seconds.</span>
            </h2>
            <p>
              Requires Python 3.11 or later. Launch locally in your browser, or
              explore the curated GR1 demo online first.
            </p>
            <div className="gs-links">
              <a
                className="text-link"
                href="./guide.md"
                target="_blank"
                rel="noreferrer"
              >
                <BookOpen size={15} /> Setup guide <ArrowUpRight size={13} />
              </a>
              <a
                className="text-link muted-link"
                href="https://github.com/lucl13/HXScope"
                target="_blank"
                rel="noreferrer"
              >
                GitHub <ArrowUpRight size={13} />
              </a>
              <a
                className="text-link muted-link"
                href="./demo.html"
                target="_blank"
                rel="noreferrer"
              >
                Live demo <ArrowUpRight size={13} />
              </a>
            </div>
          </div>
          <div className="terminal">
            <div className="terminal-head">
              <span>
                <Command size={13} /> QUICK START
              </span>
              <CopyButton text={quickStartCommands} label="Copy" />
            </div>
            <div className="terminal-body">
              <p># Install HXScope (Python 3.11+)</p>
              <code>pip install hxscope</code>
              <p># Launch the demo in your browser</p>
              <code>hxscope serve --demo --open</code>
            </div>
            <div className="terminal-foot">
              <span className="live-dot" /> Opens automatically in your browser
              · Press G for Uptake Grid
            </div>
          </div>
        </section>

        <section className="faq container">
          <div className="section-label">
            <CircleHelp size={14} />
            <span>QUESTIONS</span>
          </div>
          {faqs.map(([q, a]) => (
            <details key={q}>
              <summary>
                {q}
                <ChevronDown size={15} />
              </summary>
              <p>{a}</p>
            </details>
          ))}
        </section>
      </main>
      <footer className="container">
        <Logo />
        <span>Open-source HX-MS analysis studio.</span>
        <div className="footer-links">
          <a
            href="https://github.com/lucl13/HXScope"
            target="_blank"
            rel="noreferrer"
          >
            GitHub <ArrowUpRight size={12} />
          </a>
          <a href="./demo.html" target="_blank" rel="noreferrer">
            Live Demo <ArrowUpRight size={12} />
          </a>
          <a href="./guide.md" target="_blank" rel="noreferrer">
            Setup Guide <ArrowUpRight size={12} />
          </a>
        </div>
        <span className="copyright">© {new Date().getFullYear()} HXScope</span>
      </footer>
    </>
  );
}

createRoot(document.getElementById("root")).render(<App />);
