# 离线路由 · AV05/06

WP2 只有本地 Mock。协议为 capabilities / quota / estimate / submit / status / fetch；没有真实模型、支付、网络请求或隐含视频产出。禁止提供真实密钥、签名地址、私人材料。演练仅用虚构参数。真实服务接入和素材外发均需新授权。

与 project.json 同级放 simulation.json。示意如下（时间 0 故意代表已过期，演练合格路径时由执行者填合成的未来 Unix 秒数）。不同测试包使用不同 package，额度 units 是同一包不变的总上限，不是已扣除账本后的余量。

    {
      "schema_version": 1,
      "request": {
        "project":"fable","shot":"S01","scene":"table","version":"1",
        "assets":[],"prompt":"一颗松果滚到桌沿","mode":"t2v",
        "seconds":5,"resolution":"720p","region":"lab","sound":false,
        "allow":["alpha"],"rights":"licensed","external":false
      },
      "providers":[{"name":"alpha","package":"gift1","model":"test:1",
                    "units":10,"expires":0,"hard_stop":true}]
    }

python -B -X utf8 scripts/director.py PROJECT route 默认 dry_run，不提交。明确要演练本地任务时才加 --simulate。模式 t2v / i2v / reference / first_last，非文生视频要列出参考文件 SHA-256；assets 和 prompt 仅合成请求指纹。模拟 480p、720p 每秒 1 单位，1080p 每秒 2 单位，单次 1–15 秒。仅选择允许、同场一致、满足规格、有效期余量超过 60 秒且有硬停的测试包，先用近期过期的。无现金路径。

.local/mock.sqlite 是单个沙箱共享账本，同一额度池不能复制到不同项目重复计数。事务内预留并留下请求指纹，事务提交后才模拟发单。received 是回执不是媒体。fault=failed 表示已证实失败且未计费，明确授权后换 version 重试；fault=timeout 表示结果未知，原单对账前禁止重提或换厂。测试进程内的模拟远端可以找回同一笔；跨进程无远端凭证时保留 reconcile，不假装恢复成功。严禁手删在途记录释放额度。
