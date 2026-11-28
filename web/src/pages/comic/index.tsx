import { useMemo, useState } from "react";
import { App, Button, Card, Input, Select, Steps, Tag } from "antd";
import { AudioLines, BookOpenText, Clapperboard, Film, UsersRound } from "lucide-react";

import { PageHeader, WorkspacePage } from "@/components/layout/workspace-page";
import { runBackendGenerationTask } from "@/services/api/generation-task";
import { modelOptionLabel, selectableModelsByCapability, useConfigStore, useEffectiveConfig, type AiConfig } from "@/stores/use-config-store";

type Shot = {
    shot: string;
    action: string;
    dialogue: string;
    scene: string;
    panelUrl?: string;
    audioUrl?: string;
    videoUrl?: string;
    note?: string;
};

const DEFAULT_SYNOPSIS = "重生女总裁雨夜天台与背叛者对峙，霓虹城市为背景，风吹起她的丝带。";

function parseShots(text: string): Shot[] {
    const cleaned = text
        .replace(/```json/gi, "")
        .replace(/```/g, "")
        .trim();
    const start = cleaned.indexOf("[");
    const end = cleaned.lastIndexOf("]");
    const candidate = start >= 0 && end > start ? cleaned.slice(start, end + 1) : cleaned;
    const parsed = JSON.parse(candidate) as Array<Record<string, unknown>>;
    if (!Array.isArray(parsed)) throw new Error("分镜结果不是数组");
    return parsed.slice(0, 8).map((item, index) => ({
        shot: String(item.shot || `镜头 ${index + 1}`),
        action: String(item.action || ""),
        dialogue: String(item.dialogue || ""),
        scene: String(item.scene || ""),
    }));
}

function pickDefault(config: AiConfig, capability: "text" | "image" | "video" | "audio", fallbackKey: string) {
    const options = selectableModelsByCapability(config, capability);
    if (!options.length) return "";
    if (options.includes(fallbackKey) && fallbackKey) return fallbackKey;
    return options[0];
}

export default function ComicPage() {
    const { message } = App.useApp();
    const config = useEffectiveConfig();
    const isReady = useConfigStore((state) => state.config.channels.length > 0);

    const textOptions = useMemo(() => selectableModelsByCapability(config, "text"), [config]);
    const imageOptions = useMemo(() => selectableModelsByCapability(config, "image"), [config]);
    const videoOptions = useMemo(() => selectableModelsByCapability(config, "video"), [config]);
    const audioOptions = useMemo(() => selectableModelsByCapability(config, "audio"), [config]);

    const [textModel, setTextModel] = useState("");
    const [imageModel, setImageModel] = useState("");
    const [videoModel, setVideoModel] = useState("");
    const [audioModel, setAudioModel] = useState("");
    const [audioVoice, setAudioVoice] = useState("huayan");

    const resolvedTextModel = textModel || pickDefault(config, "text", config.textModel);
    const resolvedImageModel = imageModel || pickDefault(config, "image", config.imageModel);
    const resolvedVideoModel = videoModel || pickDefault(config, "video", config.videoModel);
    const resolvedAudioModel = audioModel || pickDefault(config, "audio", config.audioModel);

    const [activeStep, setActiveStep] = useState(0);
    const [synopsis, setSynopsis] = useState(DEFAULT_SYNOPSIS);
    const [shots, setShots] = useState<Shot[]>([]);
    const [breaking, setBreaking] = useState(false);

    const [charName, setCharName] = useState("LIN_WOMAN");
    const [charDna, setCharDna] = useState("young Chinese woman, oval face, high ponytail black hair with red ribbon, white qipao with blue porcelain pattern, jade bracelet on left wrist, ink-wash comic style, clean line art");
    const [sheetUrl, setSheetUrl] = useState("");
    const [sheetBusy, setSheetBusy] = useState(false);

    const [panelBusyIndex, setPanelBusyIndex] = useState(-1);
    const [batchBusy, setBatchBusy] = useState<"panels" | "audio" | "video" | "">("");
    const [audioBusyIndex, setAudioBusyIndex] = useState(-1);
    const [videoBusyIndex, setVideoBusyIndex] = useState(-1);

    const modelSelect = (value: string, options: string[], onChange: (v: string) => void, placeholder: string) => (
        <Select
            className="w-full"
            value={value || undefined}
            defaultValue={undefined}
            placeholder={options.length ? placeholder : "暂无可用模型，先去模型配置确认"}
            options={options.map((item) => ({ value: item, label: modelOptionLabel(config, item) }))}
            onChange={onChange}
            showSearch
            optionFilterProp="label"
        />
    );

    const withModel = (base: AiConfig, model: string): AiConfig => ({ ...base, model });

    const handleBreakdown = async () => {
        if (!synopsis.trim()) {
            message.warning("先写一句话梗概");
            return;
        }
        if (!resolvedTextModel) {
            message.warning("没有可用文本模型");
            return;
        }
        setBreaking(true);
        try {
            const prompt = `你是一个漫剧编剧。把下面的一句话梗概拆成4个分镜，每个分镜包含shot(景别/运镜)、action(动作)、dialogue(台词，可空)、scene(场景气氛)。只输出JSON数组，不要解释。梗概：${synopsis.trim()}`;
            const result = await runBackendGenerationTask({
                mode: "text",
                prompt,
                config: withModel(config, resolvedTextModel),
                metadata: { source: "comic-studio", stage: "breakdown" },
            });
            const parsed = parseShots(result.text || "");
            if (!parsed.length) throw new Error("分镜结果为空");
            setShots(parsed);
            setActiveStep(1);
            message.success(`已拆出 ${parsed.length} 个分镜`);
        } catch (error) {
            message.error(error instanceof Error ? error.message : "拆分镜失败");
        } finally {
            setBreaking(false);
        }
    };

    const handleSheet = async () => {
        if (!resolvedImageModel) {
            message.warning("没有可用图像模型");
            return;
        }
        setSheetBusy(true);
        try {
            const prompt = `character reference sheet of woman ${charName.trim() || "LIN_WOMAN"}, ${charDna}, front view / three-quarter view / side view / back view, four panels in a row, ink-wash comic style, clean line art, white background`;
            const result = await runBackendGenerationTask({
                mode: "image",
                prompt,
                config: { ...withModel(config, resolvedImageModel), size: "1:1", quality: "auto", count: "1" },
                metadata: { source: "comic-studio", stage: "character-sheet" },
            });
            const url = result.images?.[0]?.dataUrl || result.images?.[0]?.url || "";
            if (!url) throw new Error("没有返回角色设定图");
            if (typeof result.warning === "string" && result.warning.trim()) message.warning(result.warning.trim());
            setSheetUrl(url);
            message.success("四视图设定已生成，可作为后续分镜的人物锚点");
        } catch (error) {
            message.error(error instanceof Error ? error.message : "角色设定生成失败");
        } finally {
            setSheetBusy(false);
        }
    };

    const generatePanel = async (index: number) => {
        const target = shots[index];
        if (!target) return;
        if (!resolvedImageModel) {
            message.warning("没有可用图像模型");
            return;
        }
        setPanelBusyIndex(index);
        try {
            const prompt = `comic panel ${index + 1}, woman ${charName.trim() || "LIN_WOMAN"}, ${charDna}, ${target.action} ${target.scene}, ink-wash comic style, clean line art`;
            const result = await runBackendGenerationTask({
                mode: "image",
                prompt,
                config: { ...withModel(config, resolvedImageModel), size: "16:9", quality: "auto", count: "1" },
                referenceImages: sheetUrl ? [{ id: `sheet-${Date.now()}`, name: "character-sheet", type: "image/png", dataUrl: sheetUrl }] : [],
                metadata: { source: "comic-studio", stage: "panel", shotIndex: index },
            });
            const url = result.images?.[0]?.dataUrl || result.images?.[0]?.url || "";
            if (!url) throw new Error("没有返回分镜图");
            if (typeof result.warning === "string" && result.warning.trim()) message.warning(result.warning.trim());
            setShots((current) => current.map((item, next) => (next === index ? { ...item, panelUrl: url, note: undefined } : item)));
        } catch (error) {
            setShots((current) => current.map((item, next) => (next === index ? { ...item, note: error instanceof Error ? error.message : "分镜生成失败" } : item)));
            throw error;
        } finally {
            setPanelBusyIndex(-1);
        }
    };

    const generateAllPanels = async () => {
        if (!shots.length) {
            message.warning("先拆分镜");
            return;
        }
        setBatchBusy("panels");
        try {
            for (let index = 0; index < shots.length; index += 1) {
                // DGX 队列串行：一次只跑一张，避免显存争抢。
                // eslint-disable-next-line no-await-in-loop
                await generatePanel(index);
            }
            setActiveStep(3);
            message.success("全部分镜图已生成");
        } catch (error) {
            message.error(error instanceof Error ? error.message : "批量分镜中断");
        } finally {
            setBatchBusy("");
        }
    };

    const generateAudio = async (index: number) => {
        const target = shots[index];
        if (!target || !target.dialogue.trim()) {
            message.warning("这一镜没有台词");
            return;
        }
        if (!resolvedAudioModel) {
            message.warning("没有可用音频模型");
            return;
        }
        setAudioBusyIndex(index);
        try {
            const result = await runBackendGenerationTask({
                mode: "audio",
                prompt: target.dialogue.trim(),
                config: { ...withModel(config, resolvedAudioModel), audioVoice: audioVoice.trim() || "huayan", audioFormat: "mp3" },
                metadata: { source: "comic-studio", stage: "dialogue", shotIndex: index },
            });
            const url = result.audio?.dataUrl || result.audio?.url || "";
            if (!url) throw new Error("没有返回配音");
            if (typeof result.warning === "string" && result.warning.trim()) message.warning(result.warning.trim());
            setShots((current) => current.map((item, next) => (next === index ? { ...item, audioUrl: url, note: undefined } : item)));
        } catch (error) {
            setShots((current) => current.map((item, next) => (next === index ? { ...item, note: error instanceof Error ? error.message : "配音失败" } : item)));
            throw error;
        } finally {
            setAudioBusyIndex(-1);
        }
    };

    const generateAllAudio = async () => {
        const withDialogue = shots.map((item, index) => ({ item, index })).filter(({ item }) => item.dialogue.trim());
        if (!withDialogue.length) {
            message.warning("分镜里没有台词，先补台词");
            return;
        }
        setBatchBusy("audio");
        try {
            for (const { index } of withDialogue) {
                // eslint-disable-next-line no-await-in-loop
                await generateAudio(index);
            }
            message.success("台词配音已生成");
        } catch (error) {
            message.error(error instanceof Error ? error.message : "批量配音中断");
        } finally {
            setBatchBusy("");
        }
    };

    const generateVideo = async (index: number) => {
        const target = shots[index];
        if (!target?.panelUrl) {
            message.warning("先生成这一镜的分镜图");
            return;
        }
        if (!resolvedVideoModel) {
            message.warning("没有可用视频模型");
            return;
        }
        setVideoBusyIndex(index);
        try {
            const line = target.dialogue.trim() ? `[Dialogue: ${target.dialogue.trim()}] ` : "";
            const prompt = `${line}${target.action} ${target.scene}, cinematic comic motion, keep the same woman ${charName.trim() || "LIN_WOMAN"}, ink-wash comic style`;
            const result = await runBackendGenerationTask({
                mode: "video",
                prompt,
                config: { ...withModel(config, resolvedVideoModel), size: "16:9", videoSeconds: "6", vquality: "720" },
                referenceImages: [{ id: `panel-${index}-${Date.now()}`, name: `shot-${index + 1}`, type: "image/png", dataUrl: target.panelUrl }],
                metadata: { source: "comic-studio", stage: "clip", shotIndex: index },
            });
            const url = result.video?.dataUrl || result.video?.url || result.video?.previewUrl || "";
            if (!url) throw new Error("没有返回视频片段");
            if (typeof result.warning === "string" && result.warning.trim()) message.warning(result.warning.trim());
            setShots((current) => current.map((item, next) => (next === index ? { ...item, videoUrl: url, note: undefined } : item)));
        } catch (error) {
            setShots((current) => current.map((item, next) => (next === index ? { ...item, note: error instanceof Error ? error.message : "视频生成失败" } : item)));
            throw error;
        } finally {
            setVideoBusyIndex(-1);
        }
    };

    const generateAllVideos = async () => {
        if (!shots.some((item) => item.panelUrl)) {
            message.warning("先生成分镜图");
            return;
        }
        setBatchBusy("video");
        try {
            for (let index = 0; index < shots.length; index += 1) {
                if (!shots[index]?.panelUrl) continue;
                // H3 约 22GB 显存：逐个串行，跑完再做下一个。
                // eslint-disable-next-line no-await-in-loop
                await generateVideo(index);
            }
            setActiveStep(4);
            message.success("视频片段已生成，按合成命令拼成片即可");
        } catch (error) {
            message.error(error instanceof Error ? error.message : "批量视频中断");
        } finally {
            setBatchBusy("");
        }
    };

    return (
        <WorkspacePage>
            <PageHeader
                title="AI 漫剧工作台"
                description="剧本拆镜 → 角色设定 → 分镜生图 → 台词配音 → 镜头动画，全程调用本机已有模型，不新增并发。"
                actions={!isReady ? <Tag color="warning">模型配置同步中</Tag> : <Tag color="success">本地模型已就绪</Tag>}
            />

            <div className="mt-4 grid gap-4 xl:grid-cols-[300px_minmax(0,1fr)]">
                <Card title="本步模型" size="small">
                    <div className="flex flex-col gap-3">
                        <label className="flex flex-col gap-1 text-xs text-foreground/60">
                            剧本拆镜（文本）
                            {modelSelect(textModel || resolvedTextModel, textOptions, setTextModel, "选择文本模型")}
                        </label>
                        <label className="flex flex-col gap-1 text-xs text-foreground/60">
                            分镜生图（图像）
                            {modelSelect(imageModel || resolvedImageModel, imageOptions, setImageModel, "选择图像模型")}
                        </label>
                        <label className="flex flex-col gap-1 text-xs text-foreground/60">
                            台词配音（音频）
                            {modelSelect(audioModel || resolvedAudioModel, audioOptions, setAudioModel, "选择音频模型")}
                        </label>
                        <label className="flex flex-col gap-1 text-xs text-foreground/60">
                            角色声音
                            <Input value={audioVoice} onChange={(event) => setAudioVoice(event.target.value)} placeholder="huayan / chaowen / xiao_ya" />
                        </label>
                        <label className="flex flex-col gap-1 text-xs text-foreground/60">
                            镜头动画（视频）
                            {modelSelect(videoModel || resolvedVideoModel, videoOptions, setVideoModel, "选择视频模型")}
                        </label>
                        <p className="text-xs leading-5 text-foreground/45">面板批与视频批不要重叠跑：全部面板完成后再启动视频，DGX 同一时间只跑一个重任务。</p>
                    </div>
                </Card>

                <div className="flex min-w-0 flex-col gap-4">
                    <Steps
                        current={activeStep}
                        onChange={setActiveStep}
                        items={[
                            { title: "剧本拆镜", icon: <BookOpenText className="size-4" /> },
                            { title: "角色设定", icon: <UsersRound className="size-4" /> },
                            { title: "分镜生图", icon: <Clapperboard className="size-4" /> },
                            { title: "台词配音", icon: <AudioLines className="size-4" /> },
                            { title: "视频成片", icon: <Film className="size-4" /> },
                        ]}
                    />

                    {activeStep === 0 ? (
                        <Card title="1 · 剧本拆镜" size="small" extra={<Button type="primary" size="small" loading={breaking} onClick={() => void handleBreakdown()}>拆成 4 镜</Button>}>
                            <Input.TextArea rows={4} value={synopsis} onChange={(event) => setSynopsis(event.target.value)} placeholder="输入一句话梗概，例如：重生女总裁雨夜天台与背叛者对峙" />
                            <p className="mt-2 text-xs leading-5 text-foreground/45">调用文本模型输出 shot / action / dialogue / scene 的 JSON 数组，可直接进入下一步逐镜确认。</p>
                        </Card>
                    ) : null}

                    {activeStep === 1 ? (
                        <Card title="2 · 角色一致性设定" size="small" extra={<Button type="primary" size="small" loading={sheetBusy} onClick={() => void handleSheet()}>生成四视图</Button>}>
                            <div className="grid gap-3 md:grid-cols-2">
                                <label className="flex flex-col gap-1 text-xs text-foreground/60">
                                    触发词（每张分镜提示词都会带上）
                                    <Input value={charName} onChange={(event) => setCharName(event.target.value)} placeholder="LIN_WOMAN" />
                                </label>
                                <label className="flex flex-col gap-1 text-xs text-foreground/60">
                                    人物 DNA（脸型 / 发型 / 服装 / 画风）
                                    <Input.TextArea rows={3} value={charDna} onChange={(event) => setCharDna(event.target.value)} />
                                </label>
                            </div>
                            {sheetUrl ? <img src={sheetUrl} alt="角色四视图" className="mt-3 w-full max-w-xl rounded-lg border border-border" /> : <p className="mt-2 text-xs text-foreground/45">先生成四视图锚点，后续每个分镜都会引用它，避免换脸换装。</p>}
                        </Card>
                    ) : null}

                    {activeStep === 2 ? (
                        <Card title="3 · 分镜生图" size="small" extra={<Button type="primary" size="small" loading={batchBusy === "panels"} onClick={() => void generateAllPanels()}>逐张生成全部</Button>}>
                            {!shots.length ? <p className="text-xs text-foreground/50">还没有分镜，先回第 1 步拆镜。</p> : null}
                            <div className="grid gap-3 md:grid-cols-2">
                                {shots.map((shot, index) => (
                                    <div key={`${shot.shot}-${index}`} className="rounded-lg border border-border p-3">
                                        <p className="text-sm font-medium">{shot.shot}</p>
                                        <p className="mt-1 text-xs text-foreground/60">{shot.action} · {shot.scene}</p>
                                        {shot.dialogue ? <p className="mt-1 text-xs text-foreground/70">台词：{shot.dialogue}</p> : null}
                                        {shot.panelUrl ? <img src={shot.panelUrl} alt={shot.shot} className="mt-2 w-full rounded-md border border-border" /> : null}
                                        {shot.note ? <p className="mt-1 text-xs text-red-500">{shot.note}</p> : null}
                                        <Button className="mt-2" size="small" loading={panelBusyIndex === index} onClick={() => void generatePanel(index)}>生成本镜</Button>
                                    </div>
                                ))}
                            </div>
                        </Card>
                    ) : null}

                    {activeStep === 3 ? (
                        <Card title="4 · 台词配音" size="small" extra={<Button type="primary" size="small" loading={batchBusy === "audio"} onClick={() => void generateAllAudio()}>生成全部台词</Button>}>
                            {!shots.length ? <p className="text-xs text-foreground/50">还没有分镜。</p> : null}
                            <div className="flex flex-col gap-2">
                                {shots.map((shot, index) => (
                                    <div key={`${shot.shot}-audio-${index}`} className="flex flex-col gap-2 rounded-lg border border-border p-3 sm:flex-row sm:items-center">
                                        <div className="min-w-0 flex-1">
                                            <p className="text-sm font-medium">{shot.shot}</p>
                                            <p className="truncate text-xs text-foreground/60">{shot.dialogue || "（无台词）"}</p>
                                            {shot.audioUrl ? <audio className="mt-2 w-full" controls src={shot.audioUrl} /> : null}
                                        </div>
                                        <Button size="small" disabled={!shot.dialogue.trim()} loading={audioBusyIndex === index} onClick={() => void generateAudio(index)}>配音</Button>
                                    </div>
                                ))}
                            </div>
                        </Card>
                    ) : null}

                    {activeStep === 4 ? (
                        <Card title="5 · 镜头动画与成片" size="small" extra={<Button type="primary" size="small" loading={batchBusy === "video"} onClick={() => void generateAllVideos()}>逐镜生成视频</Button>}>
                            <div className="flex flex-col gap-3">
                                {shots.map((shot, index) => (
                                    <div key={`${shot.shot}-video-${index}`} className="rounded-lg border border-border p-3">
                                        <p className="text-sm font-medium">{shot.shot}</p>
                                        {shot.videoUrl ? (
                                            <video className="mt-2 w-full max-w-xl rounded-md border border-border" controls src={shot.videoUrl} />
                                        ) : (
                                            <p className="mt-1 text-xs text-foreground/50">{shot.panelUrl ? "已就绪，可生成视频" : "缺少分镜图"}</p>
                                        )}
                                        <Button className="mt-2" size="small" disabled={!shot.panelUrl} loading={videoBusyIndex === index} onClick={() => void generateVideo(index)}>生成本镜视频</Button>
                                    </div>
                                ))}
                                <div className="rounded-lg bg-surface-active p-3 text-xs leading-5 text-foreground/60">
                                    合成命令（片段全部通过后在终端执行）：
                                    <pre className="mt-1 overflow-x-auto">ls clips/ep01/*.mp4 | sed &quot;s/^/file &apos;/; s/$/&apos;/&quot; &gt; /tmp/ep01_list.txt{"\n"}ffmpeg -y -f concat -safe 0 -i /tmp/ep01_list.txt -c copy ep01_final.mp4</pre>
                                </div>
                            </div>
                        </Card>
                    ) : null}

                    <Card title="分镜总览" size="small">
                        {!shots.length ? (
                            <p className="text-xs text-foreground/50">第 1 步拆镜后，这里会出现 shot / action / dialogue / scene 的确认表。</p>
                        ) : (
                            <div className="flex flex-col gap-2">
                                {shots.map((shot, index) => (
                                    <div key={`${shot.shot}-overview-${index}`} className="flex flex-wrap items-center gap-2 text-xs">
                                        <Tag>{`镜 ${index + 1}`}</Tag>
                                        <span className="min-w-0 flex-1 truncate text-foreground/70">{shot.action} · {shot.scene}</span>
                                        {shot.panelUrl ? <Tag color="success">图</Tag> : <Tag>缺图</Tag>}
                                        {shot.dialogue ? (shot.audioUrl ? <Tag color="success">音</Tag> : <Tag color="warning">缺音</Tag>) : <Tag>无台词</Tag>}
                                        {shot.videoUrl ? <Tag color="success">片</Tag> : <Tag>缺片</Tag>}
                                    </div>
                                ))}
                            </div>
                        )}
                    </Card>
                </div>
            </div>
        </WorkspacePage>
    );
}
