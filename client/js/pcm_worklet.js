// AudioWorkletProcessor: downsamples microphone audio to 16 kHz mono Int16 PCM chunks
class RelayPcmProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this._targetRate = 16000;
    this._ratio = sampleRate / this._targetRate;
    this._acc = [];
    this._phase = 0;
    // Emit ~250 ms chunks (4000 samples @ 16 kHz)
    this._chunkSamples = 4000;
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0] || !input[0].length) return true;
    const ch0 = input[0];
    const ratio = this._ratio;

    if (ratio <= 1.001) {
      for (let i = 0; i < ch0.length; i++) {
        const s = Math.max(-1, Math.min(1, ch0[i]));
        this._acc.push(s < 0 ? Math.round(s * 32768) : Math.round(s * 32767));
      }
    } else {
      // Boxcar-average samples per output step to suppress high-frequency aliasing
      let pos = this._phase;
      while (pos < ch0.length) {
        const start = Math.floor(pos);
        const end = Math.min(ch0.length, Math.max(start + 1, Math.floor(pos + ratio)));
        let sum = 0;
        for (let k = start; k < end; k++) sum += ch0[k];
        const avg = Math.max(-1, Math.min(1, sum / (end - start)));
        this._acc.push(avg < 0 ? Math.round(avg * 32768) : Math.round(avg * 32767));
        pos += ratio;
      }
      this._phase = pos - ch0.length;
    }

    if (this._acc.length >= this._chunkSamples) {
      const out = new Int16Array(this._acc.splice(0, this._chunkSamples));
      this.port.postMessage(out.buffer, [out.buffer]);
    }
    return true;
  }
}

registerProcessor("relay-pcm-processor", RelayPcmProcessor);
