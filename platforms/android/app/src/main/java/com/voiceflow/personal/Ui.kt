package com.voiceflow.personal

import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.view.Gravity
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView

object Ui {
    val background = Color.rgb(16, 19, 21)
    val panel = Color.rgb(29, 34, 36)
    val key = Color.rgb(43, 49, 51)
    val lime = Color.rgb(219, 248, 155)
    val text = Color.rgb(245, 248, 240)
    val muted = Color.rgb(174, 183, 178)
    val error = Color.rgb(255, 176, 162)
    fun dp(context: Context, value: Int) = (context.resources.displayMetrics.density * value).toInt()
    fun shape(color: Int, radius: Int, context: Context) = GradientDrawable().apply {
        setColor(color); cornerRadius = dp(context, radius).toFloat()
    }
    fun text(context: Context, value: String, size: Float = 16f, color: Int = text, bold: Boolean = false) =
        TextView(context).apply {
            text = value; textSize = size; setTextColor(color)
            if (bold) setTypeface(typeface, Typeface.BOLD)
        }
    fun button(context: Context, label: String, primary: Boolean = false, click: () -> Unit) = Button(context).apply {
        text = label; isAllCaps = false; textSize = 15f; gravity = Gravity.CENTER
        setTextColor(if (primary) Ui.background else Ui.text)
        background = shape(if (primary) lime else key, 14, context)
        minHeight = dp(context, 48); minimumHeight = dp(context, 48)
        setPadding(dp(context, 12), dp(context, 5), dp(context, 12), dp(context, 5))
        setOnClickListener { click() }
    }
    fun column(context: Context) = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
}
