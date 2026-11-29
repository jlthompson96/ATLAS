/**
 * AudioWorklet that copies microphone blocks (128 frames) to the main thread. Loaded with
 * `audioWorklet.addModule()` from the app's own origin (CSP `script-src 'self'`). Nothing is kept here.
 */

declare class AudioWorkletProcessor {
  readonly port: MessagePort;
}
declare function registerProcessor(name: string, ctor: new () => AudioWorkletProcessor): void;

class CaptureProcessor extends AudioWorkletProcessor {
  process(inputs: Float32Array[][]): boolean {
    const channel = inputs[0]?.[0];
    if (channel && channel.length) this.port.postMessage(channel.slice(0));
    return true;
  }
}

registerProcessor('atlas-capture', CaptureProcessor);
