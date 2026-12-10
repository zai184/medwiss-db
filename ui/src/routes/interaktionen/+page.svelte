<script lang="ts">
  import { Pill, Loader2 } from 'lucide-svelte';
  import { interactionsApi, type InteractionsResponse } from '$lib/api';

  let query = $state('');
  let result = $state<InteractionsResponse | null>(null);
  let loading = $state(false);
  let error = $state<string | null>(null);

  async function check() {
    const drugs = query
      .split(/[,;]+/)
      .map((d) => d.trim())
      .filter(Boolean);
    if (!drugs.length) return;
    loading = true;
    error = null;
    try {
      result = await interactionsApi.check(drugs);
    } catch (err: unknown) {
      result = null;
      error = err instanceof Error ? err.message : 'Abfrage fehlgeschlagen';
    } finally {
      loading = false;
    }
  }

  function onSubmit(event: Event) {
    event.preventDefault();
    check();
  }
</script>

<svelte:head>
  <title>Interaktionen | MedWiss DB</title>
</svelte:head>

<div class="interaktionen-page">
  <header class="page-header">
    <h1>Interaktionen</h1>
    <p class="subtitle">
      Offline-Prüfung auf Arzneimittelwechselwirkungen (DDInter 2.0, österreichische
      Handelsnamen über das BASG-Register).
    </p>
  </header>

  <form class="content-section check-form" onsubmit={onSubmit}>
    <label for="interaction-drugs">Wirkstoffe oder Handelsnamen, durch Komma getrennt</label>
    <div class="input-row">
      <span class="input-icon"><Pill size={18} /></span>
      <input
        id="interaction-drugs"
        type="text"
        bind:value={query}
        placeholder="z. B. Xarelto, Ibuprofen"
        autocomplete="off"
      />
      <button type="submit" disabled={loading || !query.trim()}>
        {#if loading}
          <span class="spin"><Loader2 size={16} /></span>
        {:else}
          Prüfen
        {/if}
      </button>
    </div>
  </form>

  {#if error}
    <div class="error-banner" role="alert">{error}</div>
  {/if}

  <div class="disclaimer" role="alert">
    <strong>Keine Angabe ist kein Ausschluss.</strong> „Unbekannt“ bedeutet nicht sicher,
    und DDInter ist unvollständig. Kein Ersatz für Fachinformation (SmPC),
    Pharmazie oder ärztliche Entscheidung.
  </div>

  {#if result}
    {#if result.interactions.length > 0}
      <section class="content-section">
        <h2 class="section-title">Befunde ({result.interactions.length})</h2>
        <ul class="hit-list">
          {#each result.interactions as hit (`${hit.a}-${hit.b}-${hit.level}`)}
            <li class="hit" class:major={hit.level === 'Major'} class:unknown={hit.level === 'Unknown'}>
              <span class="level">{hit.level_de}</span>
              <span class="pair">{hit.a} × {hit.b}</span>
              <span class="level-en">{hit.level}</span>
            </li>
          {/each}
        </ul>
      </section>
    {:else}
      <p class="empty">Keine Einträge zu diesen Wirkstoffen.</p>
    {/if}

    {#if result.unresolved.length > 0}
      <p class="unresolved">
        <strong>Nicht gefunden:</strong>
        {result.unresolved.join(', ')} — Handelsname unbekannt oder Wirkstoff nicht im
        Datensatz.
      </p>
    {/if}

    <p class="source">Quelle: {result.source}</p>
  {/if}
</div>

<style>
  .interaktionen-page {
    max-width: 900px;
    margin: 0 auto;
    padding: var(--space-6, 24px);
  }

  .page-header h1 {
    margin: 0 0 var(--space-2, 8px);
    font-size: var(--font-size-2xl, 1.75rem);
  }

  .subtitle {
    margin: 0;
    color: var(--color-text-secondary);
  }

  .content-section {
    background: var(--color-background-secondary);
    border: 1px solid var(--color-border);
    border-radius: var(--radius-lg, 12px);
    padding: var(--space-4, 16px);
    margin: var(--space-4, 16px) 0;
  }

  .check-form label {
    display: block;
    margin-bottom: var(--space-2, 8px);
    font-size: var(--font-size-sm, 0.875rem);
    color: var(--color-text-secondary);
  }

  .input-row {
    display: flex;
    align-items: center;
    gap: var(--space-2, 8px);
  }

  .input-icon {
    color: var(--color-text-tertiary);
    display: flex;
  }

  .input-row input {
    flex: 1;
    padding: var(--space-2, 8px) var(--space-3, 12px);
    border: 1px solid var(--color-border);
    border-radius: var(--radius-md, 8px);
    background: var(--color-background-primary);
    color: var(--color-text-primary);
    font-size: var(--font-size-base, 1rem);
  }

  .input-row input:focus {
    outline: 2px solid var(--color-primary);
    outline-offset: 1px;
  }

  .input-row button {
    display: inline-flex;
    align-items: center;
    gap: var(--space-2, 8px);
    padding: var(--space-2, 8px) var(--space-4, 16px);
    border: none;
    border-radius: var(--radius-md, 8px);
    background: var(--color-primary);
    color: var(--color-white, #fff);
    font-weight: var(--font-weight-semibold, 600);
    cursor: pointer;
  }

  .input-row button:disabled {
    opacity: 0.5;
    cursor: default;
  }

  .spin {
    animation: spin 1s linear infinite;
  }

  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }

  .error-banner {
    background: var(--color-error-subtle);
    color: var(--color-error);
    border: 1px solid var(--color-error);
    border-radius: var(--radius-md, 8px);
    padding: var(--space-3, 12px);
    margin: var(--space-3, 12px) 0;
  }

  .disclaimer {
    background: var(--color-error-subtle);
    border-left: 4px solid var(--color-error);
    border-radius: var(--radius-md, 8px);
    padding: var(--space-3, 12px);
    margin: var(--space-3, 12px) 0;
    font-size: var(--font-size-sm, 0.875rem);
  }

  .section-title {
    margin: 0 0 var(--space-3, 12px);
    font-size: var(--font-size-lg, 1.125rem);
  }

  .hit-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--space-2, 8px);
  }

  .hit {
    display: flex;
    align-items: center;
    gap: var(--space-3, 12px);
    padding: var(--space-2, 8px) var(--space-3, 12px);
    border: 1px solid var(--color-border);
    border-left: 4px solid var(--color-primary);
    border-radius: var(--radius-md, 8px);
    background: var(--color-background-primary);
  }

  .hit.major {
    border-left-color: var(--color-error);
  }

  .hit.unknown {
    border-left-style: dashed;
    border-left-color: var(--color-text-tertiary);
  }

  .level {
    font-weight: var(--font-weight-semibold, 600);
    min-width: 190px;
  }

  .pair {
    flex: 1;
  }

  .level-en {
    color: var(--color-text-tertiary);
    font-size: var(--font-size-xs, 0.75rem);
  }

  .empty {
    color: var(--color-text-secondary);
  }

  .unresolved {
    color: var(--color-text-secondary);
  }

  .source {
    color: var(--color-text-tertiary);
    font-size: var(--font-size-xs, 0.75rem);
  }
</style>
