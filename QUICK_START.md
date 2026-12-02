# 🚀 大麦抢票快速开始指南

## 📋 一键检查环境

```bash
./check_environment.sh
```

## 🎯 三步开始抢票

### 第1步：连接安卓设备
```bash
adb devices
```
不需要启动 Appium 服务；主链路使用 ADB + Scrcpy。

### 第2步：准备抢票环境
1. 在Android设备上打开大麦APP
2. 搜索目标演出（如"刘若英"）
3. 进入演出详情页面

### 第3步：开始抢票
```bash
./start_ticket_grabbing.sh
```

## ⚙️ 配置抢票参数

先复制本机配置模板（`config.jsonc` 含设备/场次，已被 `.gitignore` 忽略）：

```bash
cp damai_appium/config.example.jsonc damai_appium/config.jsonc
```

编辑 `damai_appium/config.jsonc` 文件：

```json
{
  "server_url": "http://127.0.0.1:4723",
  "keyword": "刘若英",
  "users": [
    "观演人1",
    "观演人2"
  ],
  "city": "泉州",
  "date": "10.04",
  "price": "799元",
  "price_index": 1,
  "if_commit_order": true
}
```

## 🔧 常见问题解决

### 问题1：Node.js版本不兼容
```bash
# 升级Node.js
brew upgrade node
```

### 问题2：Android设备未连接
```bash
# 启动模拟器
emulator -avd <你的 AVD 名称>

# 检查设备
adb devices
```

### 问题3：ADB 看不到设备
```bash
adb devices
```
确认手机已开启 USB 调试、数据线可传输数据，并在手机上允许调试授权。

## 📱 移动端抢票完整流程

1. **环境检查**：`./check_environment.sh`
2. **连接设备**：`adb devices` 确认在线
3. **准备设备**：在模拟器上打开大麦APP
4. **配置参数**：编辑 `config.jsonc`
5. **开始抢票**：`./start_ticket_grabbing.sh`

## ⚠️ 重要提醒

- 确保在开售时间前准备好所有环境
- 提前测试脚本运行是否正常
- 建议使用专门的测试账号
- 遵守大麦网使用条款

## 🆘 获取帮助

如果遇到问题，请：
1. 运行 `./check_environment.sh` 检查环境
2. 查看 `README.md` 详细文档
3. 检查控制台错误信息
4. 确认所有依赖已正确安装

---

**祝您抢票成功！** 🎫✨
