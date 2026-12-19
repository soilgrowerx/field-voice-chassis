# android-capture

Standalone Kotlin/JVM core extracted from a continuous BLE wearable capture pipeline.
Copy the three files under `src/main/kotlin/io/soilgrowerx/fieldvoice/` into your Android foreground service module.

## Modules

- **`CadenceUtteranceAssembler`**: 6,200 ms stitch window matched to 5-second BLE audio chunks, overlap deduplication, 0 ms bypass for direct questions (`?`) and read-back requests, and trailing radio proword `"over"` handling (with phrasal-verb guards for `"come over"` / `"start over"`).
- **`RollingContextBuffer`**: 45-second / 1,600-character rolling transcript window so a wake phrase can carry immediate prior context into the sidecar.
- **`NoiseAndDismissGate`**: RMS speech floor, isolated filler/bias-word hallucination gate, and closing proword detection (`"out"`, `"over and out"`, `"that's all"`).

## Test

```bash
gradle test
```
