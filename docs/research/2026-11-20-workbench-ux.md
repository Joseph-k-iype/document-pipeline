# Workbench UX direction and evidence

User brief: retain official IBM Carbon, improve every work area with HSBC Create-inspired visual treatment and Laws of UX, and make ontology changes upload-only. This is an operational workbench for engineers and curators. Existing real source, model consent, parsing, graph, evidence, and release controls remain authoritative.

## Primary references

- [HSBC Create overview](https://create.hsbc/external/newsfeed/create-design-system.html): modular components, accessible toolkits, consistent foundations and connected customer journeys. Detailed internal libraries require authentication. Our palette is inspired by the public reference; we do not claim proprietary HSBC component/token fidelity or use its logo or font assets.
- [Laws of UX](https://lawsofux.com/): apply Hick's Law to strategy/advanced choices; proximity/common region to related fields; Fitts's Law to reachable actions; Jakob's Law to familiar Carbon controls; flow to source/preview/context work. These are design heuristics, not measured guarantees of usability.
- [Carbon accessibility](https://www.carbondesignsystem.com/building-blocks/foundations/accessibility/overview): keep official controls, logical keyboard navigation, non-color state cues, readable contrast and understandable task sequences. Component compliance alone does not certify the app.
- [WCAG 2.2 target size](https://www.w3.org/WAI/WCAG22/Understanding/target-size-minimum.html): AA minimum 24px with specified exceptions; prefer 44px for important navigation and touch actions. Avoid claiming 44px is universally required at AA.

## Selected visual reference

Installed 12ui design skill/CLI used on the existing Structure studio. Two candidates produced; implementation owner selected B for compact header hierarchy and operational grouping. The user specified Carbon and the HSBC reference; choosing B and a crimson/stone palette is our implementation decision. Reference: `docs/verification/create-ux/12ui-direction.png`. Working run and engine evidence: `/tmp/kdocs-12ui-create-ux-20261120-v2`.

Keep Carbon semantics, IBM Plex, actual app state, current authorization and model consent. Use restrained crimson actions, charcoal navigation, warm neutral layers, consistent 8px spacing, readable body/label/metadata scales, accessible focus and reduced-motion transitions. Do not replace real workflow with static mockups or invent metrics/content from reference images.

## Audit and implementation scope

Review shared navigation, headers, forms, buttons, selects, file inputs, notifications, loading/empty/error states, tables/pagination, editors, graph/table alternatives, source evidence, theme states and responsive behavior across all seven routes. Record actual checks and remaining limits in the final verification record. Prioritize task completion over decorative motion.

Ontology authority changes: users upload immutable source files as new versions; family append requires a pinned base version. Read-only source, version catalog, diff and original download remain available. Structured and assistant ontology-edit paths must reject before effects/provider calls. Existing graph curation remains supported.
