/* Generated from src/stage/model-controls.ts; run bun tools/build_stage.mjs. */
(() => {
  // src/stage/model-controls.ts
  (() => {
    const modelName = window.model_name || "";
    if (modelName !== "DeepSeekChan" && modelName !== "DSWhale")
      return;
    const performance = window.StagePerformance;
    const actor = new URLSearchParams(location.search).get("actor") || (modelName === "DSWhale" ? "pet" : "main");
    const embeddedStage = new URLSearchParams(location.search).get("view") === "stage";
    let lastDiagnostic = 0;
    const output = document.createElement("output");
    output.id = "model-control-status";
    output.style.cssText = "position:fixed;top:36px;left:12px;font:14px sans-serif";
    output.textContent = "动作与表情：加载中";
    document.body.appendChild(output);
    let catalog, connected = false, state = {};
    let lastToken, lastReply, pending;
    const seenInteractions = new Set;
    let transportPaused = false, transportGeneration = 0, baseline = true;
    let pollTimer, unsubscribe;
    let manualUntil = 0, lastMood = 0, active;
    let motion = null, restore = null, gesture = null;
    const expressions = new Map, affected = new Set;
    let parameterIndices;
    function parameterIndex(model, id) {
      parameterIndices ??= new Map(coreOf(model).parameters.ids.map((name, index) => [name, index]));
      return parameterIndices.get(id) ?? -1;
    }
    const enabled = () => {
      if (window.__stageReactionsEnabled === false)
        return false;
      try {
        if (window.parent && window.parent !== window && window.parent.StageClient)
          return window.parent.__stageReactionsEnabled === true;
      } catch {}
      return true;
    };
    const canonical = (name) => catalog?.aliases?.[name] || name;
    const expressionByName = (name) => catalog?.expressions.find((e) => e.name === canonical(name));
    const motionByName = (name) => catalog?.motions.find((e) => e.name === name);
    const coreOf = (model) => model._model.getModel();
    function endExpression(name) {
      name = canonical(name);
      const e = expressions.get(name);
      if (e)
        e.ending = Date.now();
      for (const item of expressions.values())
        if (item.entry.requires?.map(canonical).includes(name))
          item.ending = Date.now();
    }
    function clearExpressions() {
      expressions.clear();
    }
    function enableExpression(name, until = 0, depth = 0) {
      name = canonical(name);
      const entry = expressionByName(name);
      if (!entry || depth > 5)
        return;
      for (const [other, entryState] of expressions) {
        if (other === name)
          continue;
        const e = entryState.entry;
        if (entry.slot && entry.slot === e.slot && !entry.layer && !(depth > 0 && e.layer) || !entry.slot && entry.parameters.some((id) => e.parameters.includes(id)) || entry.conflicts?.includes(other) || e.conflicts?.includes(name) || entry.breaks?.map(canonical).includes(other) || e.slot !== undefined && entry.clears?.includes(e.slot))
          endExpression(other);
      }
      expressions.set(name, { entry, started: Date.now(), until });
      entry.parameters.forEach((id) => affected.add(id));
      for (const required of entry.requires || [])
        enableExpression(required, until, depth + 1);
      for (const pair of Object.values(entry.pairs || {}))
        enableExpression(pair, until, depth + 1);
    }
    function applyExpressions(model) {
      const now = Date.now();
      for (const [name, item] of expressions) {
        if (item.until && now > item.until && !item.ending)
          item.ending = now;
        const fade = Math.max(0.01, item.entry.fadeOut ?? 0.25) * 1000;
        const weight = item.ending ? Math.max(0, 1 - (now - item.ending) / fade) : Math.min(1, (now - item.started) / (Math.max(0.01, item.entry.fadeIn ?? 0.25) * 1000));
        if (weight <= 0 && item.ending) {
          expressions.delete(name);
          continue;
        }
        for (const p of item.entry.values || []) {
          const index = parameterIndex(model, p.Id);
          if (index < 0)
            continue;
          if (p.Blend === "Add")
            model._model.addParameterValueByIndex(index, p.Value * weight);
          else if (p.Blend === "Multiply")
            model._model.multiplyParameterValueByIndex(index, 1 + (p.Value - 1) * weight);
          else
            model._model.setParameterValueByIndex(index, p.Value, weight);
        }
      }
    }
    function releaseClip(step) {
      if (!step)
        return;
      step.clip.setIsLoop(step.loop);
      step.clip.setIsLoopFadeIn(step.loopFade);
    }
    function finishMotion(model) {
      if (!motion)
        return;
      model._motionManager.stopAllMotions();
      releaseClip(motion.step);
      restore = motion.defaults;
      clearExpressions();
      for (const [name, item] of motion.previous) {
        if (!item.ending && (!item.until || item.until > Date.now()))
          expressions.set(name, item);
      }
      motion = null;
      if (active?.kind === "motion")
        active.phase = "完成并复位";
    }
    function beginMotion(model, entry) {
      if (motion)
        finishMotion(model);
      const steps = [];
      for (const required of entry.requires || []) {
        const prep = motionByName(required);
        if (prep)
          steps.push(prep);
      }
      steps.push(entry);
      motion = { steps, previous: new Map([...expressions].map(([name, item]) => [name, { ...item }])), defaults: new Map, step: null };
      const core = coreOf(model);
      for (const step of steps)
        for (const id of [...step.parameters, ...Object.keys(step.preset || {}), ...Object.keys(step.holdParams || {})]) {
          const index = core.parameters.ids.indexOf(id);
          if (index >= 0)
            motion.defaults.set(index, core.parameters.defaultValues[index]);
          affected.add(id);
        }
      return motion;
    }
    function advanceMotion(model) {
      if (!motion)
        return;
      if (motion.step && (motion.step.done || Date.now() > motion.step.deadline)) {
        releaseClip(motion.step);
        motion.step = null;
      }
      if (!motion.step) {
        const entry = motion.steps.shift();
        if (!entry) {
          finishMotion(model);
          return;
        }
        for (const conflict of entry.conflicts || [])
          endExpression(conflict);
        for (const required of entry.requires || [])
          if (expressionByName(required))
            enableExpression(required);
        const clip = model._motions.getValue(`${entry.group}_${entry.index}`);
        if (!clip) {
          finishMotion(model);
          throw new Error("动作尚未加载");
        }
        const step = {
          entry,
          clip,
          loop: clip.isLoop(),
          loopFade: clip.isLoopFadeIn(),
          done: false,
          deadline: Date.now() + Math.max(1, entry.duration + 2) * 1000
        };
        clip.setIsLoop(false);
        clip.setIsLoopFadeIn(false);
        motion.step = step;
        model._motionManager.stopAllMotions();
        model.startMotion(entry.group, entry.index, 3, () => {
          step.done = true;
        });
        if (active)
          active.phase = `播放中：${entry.name}`;
      }
      const step = motion?.step;
      if (step)
        for (const [id, value] of Object.entries({ ...step.entry.preset, ...step.entry.holdParams })) {
          const index = parameterIndex(model, id);
          if (index >= 0)
            model._model.setParameterValueByIndex(index, value);
        }
    }
    function playPerformance(model, mood, automatic = false) {
      const preset = performance.preset(modelName, mood);
      if (!preset)
        throw new Error("未知表演状态");
      enableExpression(preset.expression, Date.now() + 4500);
      gesture = { name: preset.gesture, at: Date.now(), automatic };
      const entry = motionByName(preset.motion);
      if (entry && !motion)
        beginMotion(model, entry).automatic = automatic;
      active = { kind: "performance", name: mood, phase: "表演中", automatic };
    }
    function receive(data) {
      const token = `${data.effect_at}:${data.effect_seq}`;
      if (lastToken === undefined) {
        lastToken = token;
        return;
      }
      if (token === lastToken)
        return;
      lastToken = token;
      const age = Date.now() / 1000 - Number(data.effect_at);
      if (age < 0 || age > 12 || !["both", actor].includes(data.effect_actor || "both"))
        return;
      const match = /^live2d:(reset|clear|expression|motion|performance)(?::(.+))?$/.exec(data.effect || "");
      if (match)
        pending = { kind: match[1], name: match[2] || "恢复默认", token };
    }
    function automatic(data, first = false) {
      const reply = `${data.id}:${data.at}`;
      const interactions = (data.interactions || []).filter((item) => !seenInteractions.has(`${item.id}:${item.at}`));
      for (const item of data.interactions || [])
        seenInteractions.add(`${item.id}:${item.at}`);
      while (seenInteractions.size > 128) {
        const oldest = seenInteractions.values().next().value;
        if (oldest !== undefined)
          seenInteractions.delete(oldest);
      }
      if (enabled() && Date.now() > manualUntil && !motion) {
        if (lastReply !== undefined && reply !== lastReply && Date.now() / 1000 - Number(data.at) < 10) {
          if ((data.speaker || "main") === actor) {
            const mood = performance.emotion(data.text || "");
            if (mood !== "neutral" && Date.now() - lastMood > 5000) {
              pending = { kind: "performance", name: mood, automatic: true };
              lastMood = Date.now();
            } else
              gesture = { name: "nod", at: Date.now() };
          } else
            gesture = { name: "look", at: Date.now() + 350 };
        }
        for (const item of first ? [] : interactions) {
          if (item.kind === "gift" && Date.now() / 1000 - item.at < 8)
            pending = { kind: "performance", name: "happy", automatic: true };
        }
      }
      lastReply = reply;
    }
    function accept(data, interactions = data.interactions || []) {
      state = data;
      automatic({ ...state, interactions }, baseline);
      receive(state);
      connected = true;
      baseline = false;
    }
    async function poll(own = transportGeneration) {
      if (transportPaused || own !== transportGeneration)
        return;
      try {
        const response = await fetch(`${performance.api}/state`, { cache: "no-store", signal: AbortSignal.timeout(1000) });
        if (!response.ok)
          throw new Error("舞台未连接");
        const data = await response.json();
        if (!transportPaused && own === transportGeneration)
          accept(data);
      } catch {
        if (!transportPaused && own === transportGeneration) {
          connected = false;
          state = {};
        }
      } finally {
        if (!transportPaused && own === transportGeneration)
          pollTimer = setTimeout(() => poll(own), 200);
      }
    }
    function connect() {
      transportPaused = false;
      transportGeneration++;
      baseline = true;
      lastToken = lastReply = undefined;
      try {
        const parent = window.parent;
        if (parent && parent !== window && parent.StageClient?.subscribe) {
          unsubscribe = parent.StageClient.subscribe((snapshot) => {
            if (transportPaused)
              return;
            if (snapshot.connected)
              accept(snapshot.state, snapshot.interactions);
            else {
              connected = false;
              state = {};
            }
          });
          return;
        }
      } catch {}
      poll(transportGeneration);
    }
    function errorMessage(error) {
      if (error !== null && typeof error === "object" && "message" in error) {
        return typeof error.message === "string" ? error.message : String(error.message);
      }
      return;
    }
    function apply(model, command) {
      if (["expression", "clear"].includes(command.kind) && !expressionByName(command.name))
        throw new Error("未知表情");
      if (command.kind === "performance" && !performance.preset(modelName, command.name))
        throw new Error("未知表演状态");
      if (command.kind === "motion" && !motionByName(command.name))
        throw new Error("未知动作");
      if (!command.automatic) {
        manualUntil = command.kind === "reset" ? 0 : Date.now() + 15000;
        if (motion)
          finishMotion(model);
      }
      model._expressionManager.stopAllMotions();
      if (command.kind === "reset") {
        clearExpressions();
        gesture = null;
        window.__songroomGesture = null;
        const core = coreOf(model);
        restore = new Map;
        for (const id of affected) {
          const index = core.parameters.ids.indexOf(id);
          if (index >= 0)
            restore.set(index, core.parameters.defaultValues[index]);
        }
      } else if (command.kind === "clear")
        endExpression(command.name);
      else if (command.kind === "expression")
        enableExpression(command.name);
      else if (command.kind === "motion") {
        const entry = motionByName(command.name);
        if (!entry)
          throw new Error("未知动作");
        beginMotion(model, entry);
      } else if (command.kind === "performance")
        playPerformance(model, command.name, command.automatic);
      active = { ...command, phase: command.kind === "reset" ? "已交回自动" : "已应用" };
    }
    window.Live2DModelControls = {
      beforeUpdate(model) {
        if (restore) {
          for (const [index, value] of restore)
            model._model.setParameterValueByIndex(index, value);
          model._model.saveParameters();
          restore = null;
        }
      },
      update(model) {
        if (!catalog)
          return;
        if (!enabled()) {
          if (pending?.automatic)
            pending = null;
          if (motion?.automatic)
            finishMotion(model);
          if (gesture?.automatic)
            gesture = null;
        }
        if (pending) {
          const command = pending;
          pending = null;
          try {
            apply(model, command);
          } catch (e) {
            active = { ...command, phase: `失败：${errorMessage(e)}` };
          }
        }
        try {
          advanceMotion(model);
        } catch (e) {
          active = { kind: "motion", name: "动作", phase: `失败：${errorMessage(e)}` };
        }
        const lip = window.__songroomLipStatus || {};
        const role = connected ? performance.activity(state, lip, actor) : "idle";
        if (!enabled()) {
          for (const item of expressions.values())
            if (item.until && !item.ending)
              item.ending = Date.now();
        }
        applyExpressions(model);
        const mouthIndex = parameterIndex(model, "ParamMouthOpenY");
        if (lip.ready && mouthIndex >= 0)
          model._model.setParameterValueByIndex(mouthIndex, window.__songroomLipSync || 0);
        const pose = enabled() ? performance.pose(role, actor, Date.now() / 1000, window.__songroomLipSync || 0) : {};
        if (window.__songroomGesture && Date.now() - window.__songroomGesture.at > 2500)
          window.__songroomGesture = null;
        if (window.__songroomGesture?.automatic && (!enabled() || Date.now() < manualUntil || motion))
          window.__songroomGesture = null;
        const manualGesture = window.__songroomGesture || gesture;
        if (enabled() && manualGesture) {
          const offset = performance.gesture(manualGesture.name, (Date.now() - manualGesture.at) / 1000);
          for (const [key, value] of Object.entries(offset))
            pose[key] = (pose[key] || 0) + value;
        }
        const ids = { angleX: "ParamAngleX", angleY: "ParamAngleY", angleZ: "ParamAngleZ", bodyX: "ParamBodyAngleX", bodyZ: "ParamBodyAngleZ", eyeX: "ParamEyeBallX", eyeY: "ParamEyeBallY", browY: "ParamBrowLY" };
        for (const [key, value] of Object.entries(pose)) {
          const index = parameterIndex(model, ids[key]);
          if (index >= 0)
            model._model.addParameterValueByIndex(index, value);
          if (key === "browY") {
            const right = parameterIndex(model, "ParamBrowRY");
            if (right >= 0)
              model._model.addParameterValueByIndex(right, value);
          }
        }
        if (embeddedStage && Date.now() - lastDiagnostic < 250)
          return;
        lastDiagnostic = Date.now();
        output.dataset.actor = actor;
        output.dataset.activity = role;
        output.dataset.transport = unsubscribe ? "shared" : "local";
        if (window.StageRenderBudget) {
          const budget = window.StageRenderBudget.stats;
          output.dataset.renderFps = String(budget.fps);
          output.dataset.renderedFrames = String(budget.rendered);
        }
        output.dataset.connected = output.dataset.ready = String(connected);
        output.dataset.expressions = JSON.stringify([...expressions.keys()]);
        if (active)
          for (const key of ["kind", "name", "phase", "token"])
            output.dataset[key] = active[key] || "";
        const values = {};
        for (const id of affected) {
          const index = parameterIndex(model, id);
          if (index >= 0)
            values[id] = model._model.getParameterValueByIndex(index);
        }
        output.dataset.parameters = JSON.stringify(values);
        const poseValues = {};
        for (const id of Object.values(ids)) {
          const index = parameterIndex(model, id);
          if (index >= 0)
            poseValues[id] = model._model.getParameterValueByIndex(index);
        }
        output.dataset.pose = JSON.stringify(poseValues);
        output.textContent = `${actor === "main" ? "大鲸鱼" : "小鲸鱼"} · ${role} · ${active ? `${active.name}：${active.phase}` : "已就绪"}${connected ? "" : "（服务断开）"}`;
      }
    };
    const file = modelName === "DSWhale" ? "DSWhale/DSWhale.model3.json" : "DeepSeekChan/大肥鱼.model3.json";
    fetch(`./live2d-model/${file}`, { cache: "no-store" }).then((r) => {
      if (!r.ok)
        throw new Error("模型清单不可用");
      return r.json();
    }).then((profile) => {
      catalog = profile.LocalControls;
      if (!catalog)
        throw new Error("请重启画面服务加载控制目录");
      connect();
    }).catch((e) => {
      output.textContent = errorMessage(e) || "";
    });
    window.addEventListener?.("pagehide", () => {
      transportPaused = true;
      transportGeneration++;
      clearTimeout(pollTimer);
      unsubscribe?.();
      unsubscribe = undefined;
      connected = false;
      state = {};
      if (pending?.automatic)
        pending = null;
    });
    window.addEventListener?.("pageshow", () => {
      if (transportPaused && catalog)
        connect();
    });
  })();
})();
