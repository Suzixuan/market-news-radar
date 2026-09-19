import { redirect } from "next/navigation";

/** M7：系统状态迁到 /system；保留 /settings 兼容入口，避免旧书签失效。 */
export default function Settings() {
  redirect("/system");
}