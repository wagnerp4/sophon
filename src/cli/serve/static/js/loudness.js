// Runs on the browser's sound thread: says every 50 ms how loud it was. A timer of the page would
// not do, because browsers slow it down to one a second, or less, when the window is behind others.

registerProcessor("loudness", class extends AudioWorkletProcessor {
  sum = 0;
  count = 0;

  process([input]) {
    const samples = input[0] || new Float32Array(128); // nothing comes in: silence
    for (const value of samples) this.sum += value * value;
    this.count += samples.length;
    if (this.count >= sampleRate / 20) {
      this.port.postMessage([Math.sqrt(this.sum / this.count), (this.count / sampleRate) * 1000]);
      this.sum = this.count = 0;
    }
    return true;
  }
});
