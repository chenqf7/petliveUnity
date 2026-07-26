using System;
using System.Collections.Generic;
using Newtonsoft.Json;

namespace PetCompanion.Contracts
{
    [Serializable]
    public sealed class ActionStepDto
    {
        [JsonProperty("action")]
        public string Action = string.Empty;

        [JsonProperty("duration_ms")]
        public int? DurationMs;

        [JsonProperty("speed")]
        public float? Speed;

        [JsonProperty("intensity")]
        public float? Intensity;

        [JsonProperty("tail_speed")]
        public float? TailSpeed;

        [JsonProperty("loops")]
        public int? Loops;

        [JsonProperty("target")]
        public string Target = string.Empty;

        [JsonProperty("variant")]
        public string Variant = string.Empty;
    }

    [Serializable]
    public sealed class ActionPlanDto
    {
        [JsonProperty("schema_version")]
        public string SchemaVersion = string.Empty;

        [JsonProperty("plan_id")]
        public string PlanId = string.Empty;

        [JsonProperty("source")]
        public string Source = string.Empty;

        [JsonProperty("steps")]
        public List<ActionStepDto> Steps = new List<ActionStepDto>();

        [JsonProperty("interrupt_policy")]
        public string InterruptPolicy = string.Empty;

        [JsonProperty("fallback_action")]
        public string FallbackAction = string.Empty;
    }
}
