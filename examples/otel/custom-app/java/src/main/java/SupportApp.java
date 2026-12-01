import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.Tracer;
import io.opentelemetry.context.Scope;
import io.opentelemetry.sdk.OpenTelemetrySdk;
import io.opentelemetry.sdk.autoconfigure.AutoConfiguredOpenTelemetrySdk;
import java.util.Locale;
import java.util.Map;

/** A local classifier. No provider credentials or fabricated model telemetry. */
public class SupportApp {
    public static void main(String[] args) {
        OpenTelemetrySdk sdk = AutoConfiguredOpenTelemetrySdk.builder()
            .addPropertiesSupplier(() -> Map.of(
                "otel.service.name", "support-classifier-java",
                "otel.resource.attributes", "clawmetry.application.version=1",
                "otel.exporter.otlp.protocol", "http/protobuf",
                "otel.exporter.otlp.endpoint", "http://127.0.0.1:8900",
                "otel.metrics.exporter", "none", "otel.logs.exporter", "none"))
            .build().getOpenTelemetrySdk();
        Tracer tracer = sdk.getTracer("custom-app-java");
        try {
            Span root = tracer.spanBuilder("handle request").startSpan();
            try (Scope parent = root.makeCurrent()) {
                Span prediction = tracer.spanBuilder("predict category").startSpan();
                String category;
                try (Scope child = prediction.makeCurrent()) {
                    String text = (args.length > 0 ? args[0] : "My invoice payment failed").toLowerCase(Locale.ROOT);
                    category = text.contains("invoice") || text.contains("payment") ? "billing" : "general";
                } finally {
                    prediction.end();
                }
                System.out.println("{\"category\":\"" + category + "\",\"trace_id\":\"" + root.getSpanContext().getTraceId() + "\"}");
            } finally {
                root.end();
            }
        } finally {
            sdk.close();
        }
    }
}
