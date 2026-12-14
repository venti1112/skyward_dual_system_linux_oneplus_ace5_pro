# Linux for OnePlus Ace 5 Pro

OnePlus Ace 5 Pro / PKR110（`hummer`，Qualcomm SM8750）的 Linux 适配与系统镜像构建工程。内核基于 Linux v7.2.9，保留完整上游源码树，并包含配套启动程序、固件、Mesa 修改和系统镜像构建功能。

当前系统配置为 Ubuntu 26.10 ARM64。启动镜像按 Android 的分区约定制作：内核（内建 hummer DTB）放在 `boot.img`，initramfs 放在 `init_boot.img`。构建脚本不连接或刷写手机。

## 工程结构

| 路径 | 内容 |
| --- | --- |
| `arch`、`drivers`、`sound` 等 | 内核源码及设备适配，保留上游目录结构 |
| `build.py` | 统一的内核、系统和 boot 构建入口 |
| `cfg.toml` | 系统版本、内核输入、分区 UUID 及本地化配置 |
| `dev/init` | initramfs 启动和硬件探测源码、模块清单、UFS 容量校验数据 |
| `dev/mesa` | 固定上游版本、修改源码、ARM64 依赖清单与 Mesa 打包工具 |
| `dev/qcom-adsp` | ADSP 固件 |
| `dev/qcom-audio` | 高通平台音频拓扑及 SIA 功放数据 |
| `dev/qcom-bt` | Qualcomm Atheros 蓝牙固件 |
| `dev/qcom-gpu` | GPU 固件及其许可证、来源和校验记录 |
| `dev/qcom-wifi` | Wi-Fi 固件及来源清单，无额外 firmware 父目录 |
| `dev/firmware.sha256`、`dev/references.json` | 固件校验清单与适配来源记录 |
| `tools/testing/ace5pro/test_build.py` | 构建入口回归测试 |
| `out` | 内核、缓存、临时文件和镜像产物，不提交到 Git |

`qcom-*` 表示高通平台对应功能的配套输入，并不表示所有文件均由高通提供；例如音频目录含 SIA 功放数据。`mesa` 是独立开源图形项目，`init` 是启动程序，不使用厂商前缀。

## 构建环境

使用 Linux x86_64 主机或 WSL；现有环境为 Ubuntu 26.10 / WSL。统一入口使用 `tomllib` 和 `hashlib.file_digest`，需要 **Python 3.11 或更新版本**。

仅构建内核所需依赖（Ubuntu/Debian）：

```bash
sudo apt install build-essential clang llvm lld bc bison flex libssl-dev libelf-dev python3
```

完整系统构建额外需要 ARM64 交叉工具链、rootfs 和 Mesa 打包依赖：

```bash
sudo apt install git gcc-aarch64-linux-gnu g++-aarch64-linux-gnu libc6-dev-arm64-cross kmod e2fsprogs android-sdk-libsparse-utils qemu-user qemu-user-binfmt ubuntu-keyring meson ninja-build pkgconf glslang-tools libwayland-bin python3-mako python3-yaml python3-packaging sudo util-linux tar gpgv lz4
```

内核使用 `ARCH=arm64 LLVM=1 LLVM_IAS=1`，需要 PATH 中可用的 `clang`、`ld.lld` 和 `llvm-*`；原内核工程使用 Clang/LLD 22.1.8 验证。完整 rootfs 构建需要联网、sudo 权限，以及启用且带 `F` 标志的 ARM64 binfmt 注册。`-nr` 不制作 rootfs、不下载系统包，但仍需要 `aarch64-linux-gnu-gcc`、`depmod`、`modinfo` 和 `llvm-strip` 来构建 initramfs 并暂存模块。

### 启动镜像与 DTB

`oneplus_ace5_pro_defconfig` 启用 `CONFIG_BUILTIN_DTB`，把 `arch/arm64/boot/dts/qcom/sm8750-oneplus-hummer.dtb` 链进内核 Image。启动时内核优先使用这份内建 DTB：Android bootloader 传下来的是 vendor_boot + dtbo 的 downstream 设备树，与主线不兼容；内核只从那份树里读取 `linux,initrd-start/end`，把 bootloader 已装入内存的 initrd 接管过来。

`boot.img` 使用 Android v4 头，只放内核；`init_boot.img` 使用同样的头，只放 LZ4 压缩的 `initramfs.cpio.lz4`，与手机原厂 init_boot 的 ramdisk 格式一致。Skyward 安装第二系统时会把它自己的 `/skyward/map` 追加到 init_boot 的 ramdisk；initramfs 启动后调用它，把 data 分区里的根区域映射成块设备并挂载。没有该程序时（例如单独刷入本工程镜像）仍按 UUID 扫描 UFS 分区找根。

## 构建方式

以下命令均在本仓库根目录运行。

### 完整构建

```bash
python3 build.py
python3 build.py -j 8
```

先编译内核、hummer DTB 和模块，再构建 Mesa、配置 Ubuntu rootfs、生成 initramfs，输出 boot、init_boot、ext4 rootfs 和供 fastboot 使用的 Android sparse rootfs。

默认 rootfs 缓存为 `out/ubuntu-rootfs`。不存在时创建并配置；已存在且包含包数据库时同步当前模块和配套数据后重新生成镜像，并非每次清空缓存重装系统。默认系统版本、Ubuntu Base 下载地址和校验值以 `cfg.toml` 为准，当前配置的 Base 来源为 26.10 beta。

### 仅构建内核

```bash
python3 build.py -k
python3 build.py -k -j 8
python3 build.py -k --out out/debug
```

`-k` 只编译内核、DTB 和模块，不读取 `cfg.toml`，不需要 rootfs 输入。默认输出为 `out/kernel`。

全新输出目录会自动应用 `oneplus_ace5_pro_defconfig`；已有 `.config` 则保留，并执行 `olddefconfig` 更新配置。无需再手动初始化设备 defconfig。

### 仅重新打包 boot

```bash
python3 build.py -nr
```

`-nr` / `--no-rootfs`：**复用已经编译好的内核、DTB 和模块，不调用内核编译**，只制作 initramfs 并打包 boot 与 init_boot。不生成 rootfs，也不要求存在 rootfs 缓存。

因此修改内核后先运行 `python3 build.py -k`，再运行 `python3 build.py -nr`。

### 复用指定 rootfs

```bash
python3 build.py -r out/ubuntu-rootfs
```

`-r DIR` / `--rootfs DIR` 复用指定 rootfs，编译内核并同步模块、固件和系统配置，再生成系统及 boot 镜像。缓存目录必须位于本仓库 `out` 内，目录名以 `ubuntu-` 开头。此模式不是完整发行版升级入口。

### 其他参数

| 参数 | 含义 |
| --- | --- |
| `-j N` / `--jobs N` | 内核并行任务数，默认不超过 12 |
| `--out DIR` | 内核输出/输入目录，必须是本仓库 `out` 的子目录；不改变镜像输出位置 |
| `-b ID` / `--build-id ID` | 镜像构建标识，默认当前日期时间；只能使用 ASCII 字母、数字、点、下划线和连字符，首字符为字母或数字，最长 63 字符 |
| 最后的可选位置参数 | 镜像输出父目录，默认 `out`，每次在其中创建新的构建标识目录 |

```bash
python3 build.py -nr --out out/debug
python3 build.py -nr -b 26.11.1 out/releases
```

镜像模式默认从 `cfg.toml` 的 `inputs.kernel` 读取内核输出目录，`--out` 可覆盖；仅内核模式默认固定为 `out/kernel`。`-k` 不能与 rootfs、build-id 或镜像输出位置参数混用。

内核构建沿用可由环境变量覆盖的 `KBUILD_BUILD_*` 默认值：用户 `hummer`、主机 `builder`、时间戳 `2026-10-09 00:00:00 +0000`、序号 `1`。这些值用于内核构建标识，不是镜像构建时间或镜像版本。

## 缓存与产物

所有默认缓存和产物均位于 `out`：

| 路径 | 内容 |
| --- | --- |
| `out/kernel` | 内核 Image、设备树、`.ko` 模块及构建配置 |
| `out/ubuntu-rootfs` | 默认可复用 rootfs 缓存 |
| `out/downloads`、`out/apt-archives` | Ubuntu Base 和软件包缓存 |
| `out/src/mesa` | 可再生的上游 Mesa 源码检出 |
| `out/mesa` | Mesa 交叉构建、依赖和 `.deb` 包 |
| `out/modules-*` | 与内核版本和内容哈希匹配的镜像模块暂存 |
| `out/构建标识` | 每次镜像构建的产物、清单和日志 |

内核主要产物：

```text
out/kernel/arch/arm64/boot/Image
out/kernel/arch/arm64/boot/dts/qcom/sm8750-oneplus-hummer.dtb
out/kernel/modules.order
out/kernel/Module.symvers
out/kernel/.config
```

完整镜像构建包含 `boot.img`、`init_boot.img`、`initramfs.cpio.lz4`、`rootfs.img`、`rootfs-fastboot.img`、`packages.tsv`、`manifest.json`、`SHA256SUMS` 和 `build.log`。`-nr` 不生成 rootfs 及其包清单。

`out/latest` 指向最新成功的镜像构建，`out/boot.img`、`out/init_boot.img` 等为快捷链接。仅打包 boot 时保留原有 rootfs 快捷链接的有效目标，不会把它们改指向没有 rootfs 的新目录。

生成的 rootfs 为 UFS 上持久化读写的 ext4，配置 UUID 和 label 由 `cfg.toml` 决定，默认自动扩展文件系统。首次登录使用 GNOME Initial Setup，不预置用户名或密码。镜像构建不会执行任何手机刷写操作。

## Mesa 与固件维护

生成 rootfs 时自动构建并安装 `mesa-sm8750`。也可单独运行 Mesa 打包工具：

```bash
python3 dev/mesa/build.py
```

`dev/mesa/upstream.json` 固定 Mesa 上游提交，`dev/mesa/overlay` 保存实际修改源码；`dependencies.json` 固定 ARM64 依赖版本、下载地址和 SHA512。软件包输出为 `out/mesa/mesa-sm8750.deb`。不要在可再生的 `out/src/mesa` 中保存修改。

工程目录名不改变驱动要求的运行时目录：蓝牙仍安装到 `/lib/firmware/qca`，Wi-Fi 到 `/lib/firmware/ath12k/PEACH/hw2.0`，GPU 到 `/lib/firmware/qcom`。固件内部文件名保持不变。

`dev/firmware.sha256` 是输入固件的校验清单，回归测试会逐项验证；更新固件时需同步更新清单。`dev/references.json` 及各目录已有的许可证、来源清单应随对应文件一并保留。

`dev/init/disks.txt` 不是日志或分区表，而是当前设备的六个 UFS 逻辑磁盘容量/4096 字节扇区校验数据。启动探测按容量和扇区大小匹配，不按表中标识字符串或参考磁盘名匹配；校验失败会停止进入系统。它会打包为 initramfs 内的 `/reference/disks.txt`，不可单独删除，不同存储容量版本需要相应数据。

## 设备源码

| 路径 | 内容 |
| --- | --- |
| `arch/arm64/boot/dts/qcom/sm8750-oneplus-hummer.dts` | 设备树入口、硬件描述与内存保留 |
| `arch/arm64/boot/dts/qcom/sm8750-oneplus-hummer-bringup.dtsi` | 外设启用配置 |
| `arch/arm64/boot/dts/qcom/sm8750-oneplus-hummer-display.dtsi` | 面板与显示链路 |
| `arch/arm64/boot/dts/qcom/sm8750-oneplus-hummer-pmics.dtsi` | 板级 PMIC 配置 |
| `arch/arm64/boot/dts/qcom/sm8750-oneplus-hummer-regulators.dtsi` | 电源约束 |
| `arch/arm64/boot/dts/qcom/oplus_chg` | 充电相关设备树片段 |
| `arch/arm64/configs/oneplus_ace5_pro_defconfig` | 设备构建配置 |

内核适配涉及 PSCI 复位、RPMh、SM8750 interconnect、pmic_glink、ath12k WCN7861 上电与 QMI、MSM 显示/DSI/面板、OPLUS 充电与电量计、S3910 触控及启动诊断。

历史记录中的上游基线提交为 `5fce161649b4d779d1b76d9fcd52dc77779774b8`。当前仓库历史经过压缩，不包含该提交，无法在本仓库直接核验这一历史基线。

## 设备适配情况

以下为已有设备适配记录，不代表当前新生成镜像已完成全量实机回归：

| 功能 | 原有记录 |
| :--- | :---: |
| CPU | ✅ |
| GPU | ✅ |
| UFS | ✅ |
| 触控 | ✅ |
| WLAN | ✅ |
| 蓝牙 | ✅ |
| USB | ✅ |
| 电池 | ✅ |
| 摄像头 | ❌ |
| 闪光灯 | ✅ |
| 扬声器 | ✅ |
| 麦克风 | ✅ |

## 在 Android 与 Linux 之间切换

Skyward 把两套系统的 boot set 轮流写进**同一个槽位**的 `boot` / `init_boot`：切到 Linux 时把原厂的写进 store、把本系统的写进分区；切回时反过来。执行切换的是 Skyward 的 recovery，而这块手机的 `recovery` 分区里没有内核（原厂和 Skyward 的镜像 `kernel_size` 都是 0），bootloader 会用 `boot` 分区的内核配它的 ramdisk 启动。

所以只要本系统的内核占着 `boot`，`boot-recovery`、`fastboot reboot recovery` 都起不来 Skyward（Android 用户态跑不到主线内核上），必须由 Linux 侧把原厂的 boot set 写回分区。镜像里的 `/usr/local/sbin/skyward-android` 做这件事：

```bash
sudo skyward-android --check    # 只读：挂 /metadata 并核对 store 里的镜像与记录的 SHA-256
sudo skyward-android            # 写回原厂 boot set，再让 Skyward 自己完成切换并重启进 Android
sudo skyward-android --recovery # 写回后停在 Skyward 的菜单，由用户自己选
sudo skyward-android --no-reboot
```

它按 `/metadata/skyward/systems.toml` 里的 `store.area.extents` 用 dm-linear 映射 data 分区中的 store，取出 `saved.entry` 那一条（原厂 boot.img + init_boot.img），校验两个 SHA-256 后才写入 `occupied` 指向的槽位。因此需要内核能挂 f2fs（本配置已启用 `CONFIG_F2FS_FS`）——只读挂载 `/metadata`，data 分区本身不挂载、不经过 f2fs。

写完之后默认往 `misc` 里留 `boot-recovery --switch_system=installed`：此时 `boot` 已经是原厂内核，Skyward 的 recovery 能正常启动，由它执行切换并更新自己的 `occupied` / `written`，所以下次进 Skyward 不会再显示“当前系统是 Ubuntu”。`--recovery` 只留 `boot-recovery`，进菜单不直接切换。

GNOME 的电源菜单里也有三项：重启到 Android、重启到 Recovery、重启到 fastboot（扩展 `skyward@oneplus.ace5pro`，由 `modes/ubuntu.json` 启用，polkit 允许当前活动用户免密执行该工具）。登录界面不加载它：GDM 跑的是另一个 shell 实例和 gdm session mode。

进 fastboot 不走 reboot reason——主线内核的复位走 PSCI，不携带原因，实测 ABL 直接起槽位。ABL 读的是 pmk8550 SDAM（0x7100）偏移 `0x48` 那个字节的 bits[7:1]：`0x01` 是 recovery、`0x02` 是 fastboot，所以工具直接写这颗 nvmem（`CONFIG_NVMEM_SPMI_SDAM`）再正常关机，与 `hummer-reboot bootloader` 同一套做法。`--recovery` 先写回原厂 boot set（recovery 需要用槽位里的内核），再用同一个原因进 recovery 菜单。

## 验证与源码保存

```bash
python3 -B tools/testing/ace5pro/test_build.py
```

当前 9 组回归覆盖参数与模式分派、构建锁、内核配置初始化/保留、路径约束、固件校验及 Git 可见性、UFS 数据格式、boot payload、全新/复用 rootfs 的模拟流程和输出链接。

当前入口已实际完成 `-k` 内核构建和 `-nr` boot 打包，验证了内核、模块与 boot payload；目录命名调整前后生成的 initramfs 逐字节相同。完整 rootfs 流程只做了模拟测试，本次实机使用的是 CI 构建的 rootfs 配本地编译的内核。

实机已验证：Android 规范启动（boot 内核 + init_boot initramfs + 内建 DTB）、6 个 UFS LUN 全部枚举并匹配容量、Skyward 的 `/skyward/map` 映射出 ext4 根并以读写挂载、systemd 启动到图形界面、以及用 `skyward-android` 从 Linux 写回原厂 boot set 重启进 Android。`skyward-android` 在设备上以 `--check` 核对过 store 内容与回读的 SHA-256。

提交根目录构建文件、完整内核源码、`dev` 配套输入和回归测试。`out`、缓存及 Python 字节码不提交；必需的 `.bin` / `.elf` 已有 `dev` 范围的忽略例外，不应遗漏。许可证和来源记录随对应文件保存；校验清单不替代各文件的再分发授权。

Windows on ARM 适配和 UEFI 分别在独立工程中维护；本工程的 Linux 启动镜像不依赖 UEFI。
