<script lang="ts">
  // Shown where ATLAS's reply will appear, while it is being worked out. Decorative for screen readers: LiveRegions
  // already announces each state change once. Only transform and opacity are animated (cheap on the Pi's kiosk), and
  // the resting styles are the reduced-motion look: a still ring, the words and three full dots.
  let { waking = false }: { waking?: boolean } = $props();
</script>

<div class="working" class:waking data-testid="working" aria-hidden="true">
  <span class="who mono">atlas ▸</span>
  <span class="ring"></span>
  <span class="words">{waking ? 'Waking the desktop' : 'Thinking'}</span>
  <span class="dots"><i></i><i></i><i></i></span>
</div>

<style>
  .working {
    --tone: var(--accent);
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 30px;
    animation: appear 200ms ease-out;
  }
  .working.waking {
    --tone: var(--warn);
  }
  .who {
    color: var(--accent);
    font-size: 0.78rem;
  }
  .ring {
    position: relative;
    flex: none;
    width: 22px;
    height: 22px;
  }
  .ring::before,
  .ring::after {
    content: '';
    position: absolute;
    border: 2px solid transparent;
    border-radius: 50%;
  }
  .ring::before {
    inset: 0;
    border-top-color: var(--tone);
    border-right-color: var(--tone);
    animation: spin 1.1s linear infinite;
  }
  .ring::after {
    inset: 5px;
    border-bottom-color: var(--text);
    border-left-color: var(--text);
    animation: spin 0.8s linear infinite reverse;
  }
  .words {
    color: var(--text);
    letter-spacing: 0.06em;
  }
  .dots {
    display: inline-flex;
    gap: 5px;
  }
  .dots i {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--tone);
    animation: pulse 1.2s ease-in-out infinite;
  }
  .dots i:nth-child(2) {
    animation-delay: 0.16s;
  }
  .dots i:nth-child(3) {
    animation-delay: 0.32s;
  }
  @keyframes appear {
    from {
      opacity: 0;
    }
  }
  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }
  @keyframes pulse {
    0%,
    70%,
    100% {
      opacity: 0.25;
      transform: scale(0.75);
    }
    35% {
      opacity: 1;
      transform: scale(1.15);
    }
  }
</style>
