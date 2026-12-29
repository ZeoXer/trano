---
title: S - Single Responsibility Principle
date: '2026-03-18'
updated: '2026-05-22'
category: solid
tags: []
summary: Single Responsibility Principle 指的是單一職責的原則，也就是對於一個軟體元件 (software component)，例如 class、method、function 或是 module，只需要負責做「一件事情」。
legacy_id: 63
---

## 單一職責原則
Single Responsibility Principle 指的是單一職責的原則，也就是對於一個軟體元件 (software component)，例如 class、method、function 或是 module，只需要負責做「一件事情」。比起設計出一把功能多樣的瑞士刀，不如設計好幾把刀或工具，讓每樣物品能夠好好的處理它應該要負責的工作。

## Cohesion
Cohesion 簡單來說是代表關聯程度的高低，例如以下面的例子來說，上面的 `calculateArea` 和 `calculatePerimeter` 相關程度比較高，而 `draw` 和 `rotate` 也比較有相關性，但兩組之間的關聯性就相對低，因此可以對其進行拆分保持同一層級的關聯程度是高的狀態。

```java
public class Square
{
    int side = 5;

    public int CalculateArea()
    {
        return side * side;
    }

    public int CalculatePerimeter()
    {
        return side * 4
    }

    public void Draw()
    {
        if (highResolusionMonitor)
        {
            // Render high resolution image of the square...
        }
        else
        {
            // Render normal image of the square...
        }
    }

    public void Rotate(int degree)
    {
        // Rotate the square of the clockwise to the required degree...
    }
}
```

拆分後可以寫成：

```java
public class Square
{
    int side = 5;

    public int CalculateArea()
    {
        return side * side;
    }

    public int CalculatePerimeter()
    {
        return side * 4
    }
}

public class SquareUI
{
    public void Draw()
    {
        if (highResolusionMonitor)
        {
            // Render high resolution image of the square...
        }
        else
        {
            // Render normal image of the square...
        }
    }

    public void Rotate(int degree)
    {
        // Rotate the square of the clockwise to the required degree...
    }
}
``` 

如此不同的 class 就有了對應的單一職責，能夠清楚地被區分出來每個 class 所負責處理的部分是什麼。

## Coupling
Coupling 則是代表不同軟體元件之間的耦合依賴程度，在好的設計當中我們應該要避免元件裡面出現過高的依賴，例如以下的例子中，`save` 方法需要觸碰到資料庫層的許多操作，讓 `Student` 和底層的耦合度提升，不利於後續的維護修改。 

```java
public class Student
{
    string StudentId {get; set;}
  
    public void Save()
    {
        // do lots of things to save student's info into database...
    }
}
```

因此較好的作法是將儲存的邏輯抽出來形成一個 repository，並在 `Student` 裡面從 repository 呼叫這個方法，保持兩邊的依賴不要過於緊密，各自都有明確的職責目標。

```java
public class Student
{
    string StudentId {get; set;}
  
    public void Save()
    {
        StudentRepository.Save();
    }
}

public class StudentRepository
{
    public void Save(Student student)
    {
        // do lots of things to save student's info into database...
    }
}
```
