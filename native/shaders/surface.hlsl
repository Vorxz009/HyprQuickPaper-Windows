cbuffer SurfaceParameters : register(b0)
{
    float2 panelSize;
    float hoverAmount;
    float focusAmount;
    float pressAmount;
    float clearAmount;
    float timeSeconds;
    float padding;
};

struct VertexOutput
{
    float4 position : SV_POSITION;
    float2 uv : TEXCOORD0;
};

VertexOutput VSMain(uint vertexId : SV_VertexID)
{
    VertexOutput output;
    float2 position = float2((vertexId << 1) & 2, vertexId & 2);
    output.uv = position;
    output.position = float4(position * float2(2.0, -2.0) + float2(-1.0, 1.0), 0.0, 1.0);
    return output;
}

float RoundedRectangleDistance(float2 samplePosition, float2 halfSize, float radius)
{
    float2 q = abs(samplePosition) - halfSize + radius;
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - radius;
}

float4 PSMain(VertexOutput input) : SV_TARGET
{
    float2 pixel = input.uv * panelSize;
    float radius = lerp(19.0, 22.0, max(hoverAmount, focusAmount));
    radius = lerp(radius, 25.0, pressAmount);
    float2 halfSize = panelSize * 0.5 - 1.0;
    float2 centered = pixel - panelSize * 0.5;
    float distance = RoundedRectangleDistance(centered, halfSize, radius);
    float aa = max(fwidth(distance), 0.65);
    float inside = 1.0 - smoothstep(-aa, aa, distance);
    float edgeDistance = max(-distance, 0.0);
    float edgeLight = exp(-edgeDistance / 2.8);
    float edgeRidge = exp(-pow((edgeDistance - 1.4) / 1.15, 2.0));
    float edgeFalloff = exp(-edgeDistance / 4.5);
    float innerGlow = exp(-edgeDistance / 15.0);
    float topLight = exp(-max(pixel.y - 1.0, 0.0) / 15.0);
    float bottomLight = exp(-max(panelSize.y - pixel.y - 1.0, 0.0) / 22.0);
    float diagonal = saturate(
        1.0 - abs(input.uv.x * 0.78 + input.uv.y * 0.42 - 0.38) * 5.0
    );
    float interaction = max(hoverAmount, focusAmount);
    float shimmer = 0.5 + 0.5 * sin(input.uv.x * 6.28318 + timeSeconds * 0.35);
    float2 edgeNormal = normalize(float2(ddx(distance), ddy(distance)));
    float upperSpecular = pow(
        saturate(dot(edgeNormal, normalize(float2(-0.55, -0.83)))),
        14.0
    );
    float lowerSpecular = pow(
        saturate(dot(edgeNormal, normalize(float2(0.72, 0.68)))),
        12.0
    );
    const float rimStrength = 1.99;

    float3 tint = float3(0.76, 0.86, 1.0);
    float3 color = tint * (0.48 + innerGlow * 0.16);
    color += float3(1.0, 1.0, 1.0) *
        (topLight * 0.75 + edgeLight * 0.66 + diagonal * 0.12);
    color += float3(0.72, 0.86, 1.0) *
        (bottomLight * 0.19 + shimmer * edgeLight * 0.12);
    color += float3(0.20, 0.86, 1.0) *
        (edgeFalloff * (0.16 + upperSpecular * 0.82) * rimStrength);
    color += float3(0.84, 0.48, 1.0) *
        (edgeFalloff * lowerSpecular * 0.34 * rimStrength);
    color += float3(1.0, 1.0, 1.0) *
        (edgeRidge * (0.22 + upperSpecular * 0.78) * rimStrength);

    float alpha = 0.075 + innerGlow * 0.035;
    alpha += edgeLight * lerp(0.16, 0.27, interaction);
    alpha += topLight * 0.12 + diagonal * 0.025;
    alpha += edgeFalloff * (0.045 + upperSpecular * 0.12) * rimStrength;
    alpha += edgeRidge * 0.12 * rimStrength;
    alpha += pressAmount * edgeLight * 0.05;
    alpha *= inside;
    color = saturate(color) * alpha;
    return float4(color, alpha);
}
